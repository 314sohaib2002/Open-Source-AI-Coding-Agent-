"""
Chat Panel - Modern GitHub Copilot-style conversation display with message bubbles.
Supports file/folder attachments for context.
"""

import tkinter as tk
from tkinter import filedialog
import re
from datetime import datetime
from pathlib import Path


class ChatPanel:
    """Manages the chat display with modern message bubble UI and file attachments."""

    def __init__(self, parent, colors, on_send_callback, on_stop_callback):
        self.parent = parent
        self.colors = colors
        self.on_send = on_send_callback
        self.on_stop = on_stop_callback
        self.message_count = 0
        self.attached_files = []  # List of attached file paths
        self._active_tool_card = None  # The tool card awaiting its result

        self._build_ui()

    def _build_ui(self):
        c = self.colors

        # ─── Chat Display Area ───
        chat_container = tk.Frame(self.parent, bg=c["bg_dark"])
        chat_container.pack(fill="both", expand=True)

        # Chat display with custom styling.
        # NOTE: kept in 'normal' state (not 'disabled') so the mouse can select
        # text — editing is blocked via key bindings in _setup_copy_support().
        # insertontime=0 hides the blinking caret so it still reads as read-only.
        self.chat_display = tk.Text(
            chat_container, wrap="word", state="normal",
            bg=c["bg_dark"], fg=c["text"], insertbackground=c["bg_dark"],
            insertontime=0, insertofftime=0,
            font=("Segoe UI", 11), relief="flat", padx=20, pady=15,
            # Readable selection (white on muted blue) so highlighted text stays
            # legible; inactiveselectbackground keeps it visible without focus.
            selectbackground="#264f78", selectforeground="#ffffff",
            inactiveselectbackground="#264f78",
            cursor="xterm", highlightthickness=0, borderwidth=0
        )
        
        # Scrollbar
        scrollbar = tk.Scrollbar(chat_container, command=self.chat_display.yview,
                                 bg=c["bg_medium"], troughcolor=c["bg_dark"])
        scrollbar.pack(side="right", fill="y")
        self.chat_display.config(yscrollcommand=scrollbar.set)
        self.chat_display.pack(fill="both", expand=True)

        # ─── Enable text selection & copy on the read-only chat display ───
        self._setup_copy_support()

        # ─── Configure Text Tags for Styling ───
        self._setup_tags()

        # ─── Input Area ───
        self._build_input_area()

        # ─── Onboarding welcome screen ───
        self.show_welcome()

    def _setup_copy_support(self):
        """Make the chat display read-only but fully selectable/copyable.

        The widget stays in 'normal' state so the mouse can select text; we block
        any keystroke/paste that would edit it, and add copy/select-all bindings
        plus a right-click context menu.
        """
        c = self.colors
        display = self.chat_display

        # Right-click context menu
        self.context_menu = tk.Menu(
            display, tearoff=0, bg=c["bg_light"], fg=c["text"],
            activebackground=c["accent"], activeforeground=c["bg_dark"],
            font=("Segoe UI", 9), borderwidth=0
        )
        self.context_menu.add_command(label="📋  Copy", command=self._copy_selection)
        self.context_menu.add_command(label="🔲  Select All", command=self._select_all)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="📄  Copy Entire Chat", command=self._copy_all)

        # Selection + copy
        display.bind("<Button-1>", lambda e: display.focus_set())
        display.bind("<Button-3>", self._show_context_menu)
        display.bind("<Control-c>", self._copy_selection)
        display.bind("<Control-C>", self._copy_selection)
        display.bind("<Control-a>", self._select_all)
        display.bind("<Control-A>", self._select_all)

        # Block editing (typing, paste, cut, delete) while keeping selection
        display.bind("<Key>", self._block_edit_keys)
        display.bind("<<Paste>>", lambda e: "break")
        display.bind("<<Cut>>", lambda e: "break")
        display.bind("<<Clear>>", lambda e: "break")
        display.bind("<Button-2>", lambda e: "break")  # middle-click paste

    def _block_edit_keys(self, event):
        """Allow copy/select/navigation keys; swallow anything that would edit."""
        ctrl = (event.state & 0x4) != 0
        # Allow copy / select-all / copy-via-Ctrl+Insert
        if ctrl and event.keysym.lower() in ("c", "a", "insert"):
            return None
        # Allow navigation + modifier keys (so Shift+arrows can extend a selection)
        if event.keysym in (
            "Left", "Right", "Up", "Down", "Home", "End", "Prior", "Next",
            "Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R",
        ):
            return None
        return "break"  # block typing / backspace / delete / enter

    def _show_context_menu(self, event):
        """Show the right-click context menu at the cursor position."""
        # Enable/disable Copy depending on whether there's a selection
        has_selection = bool(self.chat_display.tag_ranges("sel"))
        state = "normal" if has_selection else "disabled"
        self.context_menu.entryconfig(0, state=state)
        try:
            self.context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.context_menu.grab_release()
        return "break"

    def _copy_selection(self, event=None):
        """Copy the currently selected text to the clipboard."""
        try:
            text = self.chat_display.get("sel.first", "sel.last")
            if text:
                self.chat_display.clipboard_clear()
                self.chat_display.clipboard_append(text)
        except tk.TclError:
            pass  # Nothing selected
        return "break"

    def _select_all(self, event=None):
        """Select all text in the chat display."""
        self.chat_display.tag_add("sel", "1.0", "end-1c")
        return "break"

    def _copy_all(self, event=None):
        """Copy the entire conversation to the clipboard."""
        text = self.chat_display.get("1.0", "end-1c")
        if text.strip():
            self.chat_display.clipboard_clear()
            self.chat_display.clipboard_append(text)
        return "break"

    def refresh_tags(self):
        """Re-apply text tags from the current palette (used on live theme change)."""
        self._setup_tags()

    def _setup_tags(self):
        """Configure all text tags for message styling."""
        c = self.colors

        # User message styling (blue bubble - right aligned feel)
        self.chat_display.tag_configure("user_header",
            foreground="#60a5fa", font=("Segoe UI", 10, "bold"),
            spacing1=20, lmargin1=80)
        
        self.chat_display.tag_configure("user_text",
            background="#1e3a5f", foreground="#e0f2fe",
            font=("Segoe UI", 11), lmargin1=80, lmargin2=80,
            rmargin=20, spacing1=5, spacing3=10,
            borderwidth=1, relief="flat")

        # Assistant message styling (green/gray - left aligned)
        self.chat_display.tag_configure("assistant_header",
            foreground="#4ade80", font=("Segoe UI", 10, "bold"),
            spacing1=20, lmargin1=20)
        
        self.chat_display.tag_configure("assistant_text",
            background="#1e293b", foreground="#e2e8f0",
            font=("Segoe UI", 11), lmargin1=20, lmargin2=20,
            rmargin=80, spacing1=5, spacing3=5)

        # System messages (centered, dimmed) — theme-aware so it stays readable
        self.chat_display.tag_configure("system_text",
            foreground=c["text_dim"], font=("Segoe UI", 10, "italic"),
            spacing1=15, spacing3=15, lmargin1=50, rmargin=50)

        # Tool call styling
        self.chat_display.tag_configure("tool_header",
            foreground="#fb923c", font=("Consolas", 10, "bold"),
            lmargin1=30, spacing1=10)
        
        self.chat_display.tag_configure("tool_call",
            background="#0f172a", foreground="#7dd3fc",
            font=("Consolas", 9), lmargin1=40, lmargin2=40,
            rmargin=40, spacing1=3, spacing3=3)
        
        self.chat_display.tag_configure("tool_result",
            background="#0f172a", foreground="#86efac",
            font=("Consolas", 9), lmargin1=40, lmargin2=40,
            rmargin=40, spacing3=10)

        # Error styling
        self.chat_display.tag_configure("error_text",
            background="#450a0a", foreground="#fca5a5",
            font=("Segoe UI", 10, "bold"), lmargin1=20, lmargin2=20,
            rmargin=20, spacing1=10, spacing3=10)

        # Code block styling
        self.chat_display.tag_configure("code_block",
            background="#0d1117", foreground="#c9d1d9",
            font=("Consolas", 10), lmargin1=40, lmargin2=40,
            rmargin=40, spacing1=5, spacing3=5)
        
        self.chat_display.tag_configure("code_lang",
            background="#21262d", foreground="#8b949e",
            font=("Consolas", 9), lmargin1=40, spacing1=8)

        # Inline markdown styling (within assistant text)
        self.chat_display.tag_configure("bold",
            background="#1e293b", foreground="#f0f6fc",
            font=("Segoe UI", 11, "bold"), lmargin1=20, lmargin2=20, rmargin=80)

        self.chat_display.tag_configure("inline_code",
            background="#0d1117", foreground="#79c0ff",
            font=("Consolas", 10), lmargin1=20, lmargin2=20, rmargin=80)

        self.chat_display.tag_configure("heading",
            background="#1e293b", foreground="#7dd3fc",
            font=("Segoe UI", 12, "bold"), lmargin1=20, lmargin2=20,
            rmargin=80, spacing1=6, spacing3=3)

        # Timestamp
        self.chat_display.tag_configure("timestamp",
            foreground=c["text_dim"], font=("Segoe UI", 8))

        # Thinking indicator
        self.chat_display.tag_configure("thinking",
            foreground="#a78bfa", font=("Segoe UI", 10, "italic"),
            lmargin1=20, spacing1=15, spacing3=5)

        # Onboarding / welcome screen (theme-aware text on the page background)
        self.chat_display.tag_configure("welcome_title",
            foreground=c["text_bright"], font=("Segoe UI", 18, "bold"),
            lmargin1=40, spacing1=10, spacing3=4)
        self.chat_display.tag_configure("welcome_sub",
            foreground=c["text_dim"], font=("Segoe UI", 11),
            lmargin1=40, spacing3=10)
        self.chat_display.tag_configure("welcome_hint",
            foreground=c["text_dim"], font=("Segoe UI", 10, "italic"),
            lmargin1=40, spacing1=6)

        # Attachment indicator
        self.chat_display.tag_configure("attachment",
            background="#1e3a5f", foreground="#7dd3fc",
            font=("Segoe UI", 9, "italic"), lmargin1=80, lmargin2=80,
            rmargin=20, spacing1=3, spacing3=3)

        # Selection highlight: configure colours and RAISE the built-in "sel" tag
        # above every bubble tag so the highlight is visible over message
        # backgrounds (otherwise assistant_text/user_text paint over it).
        self.chat_display.tag_configure("sel",
            background="#264f78", foreground="#ffffff")
        self.chat_display.tag_raise("sel")

    def _build_input_area(self):
        """Build the input area with placeholder and hints."""
        c = self.colors

        # Input container with border effect
        input_outer = tk.Frame(self.parent, bg=c["border"])
        input_outer.pack(fill="x", side="bottom")

        input_frame = tk.Frame(input_outer, bg=c["bg_medium"])
        input_frame.pack(fill="both", expand=True, padx=1, pady=1)

        # Inner layout
        inner = tk.Frame(input_frame, bg=c["bg_medium"])
        inner.pack(fill="both", expand=True, padx=12, pady=10)

        # Input text area with border
        input_container = tk.Frame(inner, bg=c["bg_light"], highlightthickness=2,
                                   highlightbackground=c["border"], highlightcolor=c["accent"])
        input_container.pack(side="left", fill="both", expand=True)

        self.user_input = tk.Text(
            input_container, wrap="word", height=2,
            bg=c["bg_light"], fg=c["text"], insertbackground=c["text"],
            font=("Segoe UI", 11), relief="flat", padx=12, pady=10,
            highlightthickness=0, borderwidth=0
        )
        self.user_input.pack(fill="both", expand=True)

        # Placeholder text
        self.placeholder_text = "Ask me to write code, explain something, or help debug..."
        self.user_input.insert("1.0", self.placeholder_text)
        self.user_input.config(fg=c["text_dim"])
        self._has_placeholder = True

        # Bindings
        self.user_input.bind("<FocusIn>", self._on_focus_in)
        self.user_input.bind("<FocusOut>", self._on_focus_out)
        self.user_input.bind("<Return>", self._on_enter)
        self.user_input.bind("<Shift-Return>", lambda e: None)
        self.user_input.bind("<KeyRelease>", self._auto_resize)

        # Button frame
        btn_frame = tk.Frame(inner, bg=c["bg_medium"])
        btn_frame.pack(side="right", padx=(10, 0))

        self.send_btn = tk.Button(
            btn_frame, text="Send ➤", font=("Segoe UI", 11, "bold"),
            bg=c["accent"], fg="#1e1e2e", relief="flat",
            width=10, cursor="hand2",
            activebackground="#74c7ec", activeforeground="#1e1e2e",
            command=self._handle_send
        )
        self.send_btn.pack(pady=(0, 5))

        self.stop_btn = tk.Button(
            btn_frame, text="Stop ⏹", font=("Segoe UI", 9),
            bg=c["error"], fg="#1e1e2e", relief="flat",
            width=10, cursor="hand2",
            activebackground="#ff6b6b", activeforeground="#1e1e2e",
            command=self._handle_stop, state="disabled"
        )
        self.stop_btn.pack()

        # Attachment area (shows attached files)
        self.attachment_frame = tk.Frame(input_frame, bg=c["bg_medium"])
        self.attachment_frame.pack(fill="x", padx=12, pady=(0, 5))
        
        # Attachment buttons row
        attach_btn_frame = tk.Frame(input_frame, bg=c["bg_medium"])
        attach_btn_frame.pack(fill="x", padx=12, pady=(0, 5))
        
        self.attach_file_btn = tk.Button(
            attach_btn_frame, text="📎 Attach File", font=("Segoe UI", 9),
            bg=c["bg_light"], fg=c["text"], relief="flat",
            cursor="hand2", command=self._attach_file
        )
        self.attach_file_btn.pack(side="left", padx=(0, 5))
        
        self.attach_folder_btn = tk.Button(
            attach_btn_frame, text="📁 Attach Folder", font=("Segoe UI", 9),
            bg=c["bg_light"], fg=c["text"], relief="flat",
            cursor="hand2", command=self._attach_folder
        )
        self.attach_folder_btn.pack(side="left", padx=(0, 5))
        
        self.clear_attach_btn = tk.Button(
            attach_btn_frame, text="✕ Clear", font=("Segoe UI", 9),
            bg=c["bg_light"], fg=c["text_dim"], relief="flat",
            cursor="hand2", command=self._clear_attachments
        )
        self.clear_attach_btn.pack(side="left")
        self.clear_attach_btn.pack_forget()  # Hide initially

        # Keyboard hint
        hint_frame = tk.Frame(input_frame, bg=c["bg_medium"])
        hint_frame.pack(fill="x", padx=12, pady=(0, 8))
        
        tk.Label(
            hint_frame, text="⌨️ Enter to send • Shift+Enter for new line • Drag & drop files",
            font=("Segoe UI", 8), bg=c["bg_medium"], fg=c["text_dim"]
        ).pack(side="left")

    def _on_focus_in(self, event):
        """Remove placeholder on focus."""
        if self._has_placeholder:
            self.user_input.delete("1.0", "end")
            self.user_input.config(fg=self.colors["text"])
            self._has_placeholder = False

    def _on_focus_out(self, event):
        """Restore placeholder if empty."""
        if not self.user_input.get("1.0", "end").strip():
            self.user_input.insert("1.0", self.placeholder_text)
            self.user_input.config(fg=self.colors["text_dim"])
            self._has_placeholder = True

    def _auto_resize(self, event=None):
        """Auto-resize input area based on content (up to 5 lines)."""
        num_lines = int(self.user_input.index('end-1c').split('.')[0])
        new_height = min(max(2, num_lines), 5)
        self.user_input.config(height=new_height)

    def _on_enter(self, event):
        if not (event.state & 0x1):  # Shift not held
            self._handle_send()
            return "break"

    def _handle_send(self):
        if self._has_placeholder:
            return
        text = self.user_input.get("1.0", "end").strip()
        if text or self.attached_files:
            # Build message with attachments
            full_message = self._build_message_with_attachments(text)
            self.user_input.delete("1.0", "end")
            self.user_input.config(height=2)
            self._clear_attachments()
            self.on_send(full_message)

    def _handle_stop(self):
        self.on_stop()

    def _attach_file(self):
        """Open file dialog to attach files (supports all file types)."""
        files = filedialog.askopenfilenames(
            title="Select files to attach",
            filetypes=[
                ("All files", "*.*"),
                ("Images", "*.png *.jpg *.jpeg *.gif *.bmp *.webp *.ico *.svg"),
                ("Code files", "*.py *.js *.ts *.java *.c *.cpp *.h *.cs *.go *.rs *.rb *.php"),
                ("Text files", "*.txt *.md *.json *.yaml *.yml *.xml *.html *.css"),
                ("Documents", "*.pdf *.doc *.docx *.xls *.xlsx *.ppt *.pptx"),
                ("Data files", "*.csv *.tsv *.sql *.db *.sqlite"),
            ]
        )
        for f in files:
            if f not in self.attached_files:
                self.attached_files.append(f)
        self._update_attachment_display()

    def _attach_folder(self):
        """Open folder dialog to attach a folder."""
        folder = filedialog.askdirectory(title="Select folder to attach")
        if folder and folder not in self.attached_files:
            self.attached_files.append(folder)
            self._update_attachment_display()

    def _clear_attachments(self):
        """Clear all attachments."""
        self.attached_files = []
        self._update_attachment_display()

    def _update_attachment_display(self):
        """Update the UI to show attached files."""
        # Clear existing attachment labels
        for widget in self.attachment_frame.winfo_children():
            widget.destroy()
        
        c = self.colors
        
        if not self.attached_files:
            self.clear_attach_btn.pack_forget()
            return
        
        # Show clear button
        self.clear_attach_btn.pack(side="left")
        
        # Create labels for each attachment
        for i, filepath in enumerate(self.attached_files):
            path = Path(filepath)
            is_folder = path.is_dir()
            name = path.name
            icon = self._get_file_icon(path)
            
            # Truncate long names
            display_name = name if len(name) <= 25 else name[:22] + "..."
            
            # Create attachment chip
            chip = tk.Frame(self.attachment_frame, bg=c["bg_light"], padx=8, pady=4)
            chip.pack(side="left", padx=(0, 5), pady=2)
            
            tk.Label(chip, text=f"{icon} {display_name}", font=("Segoe UI", 9),
                    bg=c["bg_light"], fg=c["text"]).pack(side="left")
            
            # Remove button for each chip
            remove_btn = tk.Label(chip, text="✕", font=("Segoe UI", 9, "bold"),
                                 bg=c["bg_light"], fg=c["text_dim"], cursor="hand2")
            remove_btn.pack(side="left", padx=(5, 0))
            remove_btn.bind("<Button-1>", lambda e, idx=i: self._remove_attachment(idx))

    def _get_file_icon(self, path: Path) -> str:
        """Get appropriate icon for file type."""
        if path.is_dir():
            return "📁"
        
        ext = path.suffix.lower()
        
        # Images
        if ext in ('.png', '.jpg', '.jpeg', '.gif', '.bmp', '.webp', '.ico', '.svg', '.tiff'):
            return "🖼️"
        # Code
        elif ext in ('.py', '.js', '.ts', '.java', '.c', '.cpp', '.h', '.cs', '.go', '.rs', '.rb', '.php'):
            return "💻"
        # Web
        elif ext in ('.html', '.css', '.scss', '.sass', '.vue', '.jsx', '.tsx'):
            return "🌐"
        # Data
        elif ext in ('.json', '.yaml', '.yml', '.xml', '.csv', '.tsv'):
            return "📊"
        # Documents
        elif ext in ('.pdf', '.doc', '.docx', '.txt', '.md', '.rtf'):
            return "📝"
        # Spreadsheets
        elif ext in ('.xls', '.xlsx', '.numbers'):
            return "📈"
        # Presentations
        elif ext in ('.ppt', '.pptx', '.key'):
            return "📽️"
        # Database
        elif ext in ('.sql', '.db', '.sqlite', '.sqlite3'):
            return "🗄️"
        # Archives
        elif ext in ('.zip', '.tar', '.gz', '.rar', '.7z'):
            return "📦"
        # Audio
        elif ext in ('.mp3', '.wav', '.ogg', '.flac', '.m4a'):
            return "🎵"
        # Video
        elif ext in ('.mp4', '.avi', '.mov', '.mkv', '.webm'):
            return "🎬"
        # Config
        elif ext in ('.ini', '.cfg', '.conf', '.env', '.toml'):
            return "⚙️"
        else:
            return "📄"

    def _remove_attachment(self, index: int):
        """Remove a specific attachment."""
        if 0 <= index < len(self.attached_files):
            del self.attached_files[index]
            self._update_attachment_display()

    def _build_message_with_attachments(self, text: str) -> str:
        """Build the final message including file contents from attachments."""
        if not self.attached_files:
            return text
        
        parts = []
        
        # Add attached file contents
        for filepath in self.attached_files:
            path = Path(filepath)
            if path.is_file():
                file_info = self._read_file_content(path)
                parts.append(file_info)
            elif path.is_dir():
                folder_info = self._read_folder_info(path)
                parts.append(f"[Attached Folder: {path.name}]\n{folder_info}")
        
        # Add user message
        if text:
            parts.append(text)
        
        return "\n\n".join(parts)

    def _is_binary_file(self, path: Path) -> bool:
        """Check if a file is binary (non-text)."""
        binary_extensions = {
            # Images
            '.png', '.jpg', '.jpeg', '.gif', '.bmp', '.webp', '.ico', '.svg', '.tiff', '.psd', '.ai',
            # Audio
            '.mp3', '.wav', '.ogg', '.flac', '.m4a', '.aac',
            # Video
            '.mp4', '.avi', '.mov', '.mkv', '.webm', '.wmv', '.flv',
            # Archives
            '.zip', '.tar', '.gz', '.rar', '.7z', '.bz2',
            # Documents (binary)
            '.pdf', '.doc', '.docx', '.xls', '.xlsx', '.ppt', '.pptx',
            # Executables
            '.exe', '.dll', '.so', '.dylib', '.bin',
            # Database
            '.db', '.sqlite', '.sqlite3',
            # Fonts
            '.ttf', '.otf', '.woff', '.woff2',
            # Other
            '.pyc', '.class', '.o', '.obj'
        }
        return path.suffix.lower() in binary_extensions

    def _read_file_content(self, path: Path, max_chars: int = 10000) -> str:
        """Read file content with size limit. Handles binary files appropriately."""
        try:
            size = path.stat().st_size

            # Handle binary files
            if self._is_binary_file(path):
                file_type = self._get_file_type_description(path)
                return f"[Attached File: {path.name}]\n(Binary file: {file_type}, {self._format_size(size)})\nPath: {path}"
            
            # Handle text files
            content = path.read_text(encoding='utf-8', errors='replace')
            if len(content) > max_chars:
                content = content[:max_chars] + f"\n\n... (truncated, {len(content)} total chars)"
            return f"[Attached File: {path.name}]\n```\n{content}\n```"
            
        except Exception as e:
            return f"[Attached File: {path.name}]\nError reading file: {e}"

    def _get_file_type_description(self, path: Path) -> str:
        """Get a human-readable description of the file type."""
        ext = path.suffix.lower()
        
        descriptions = {
            # Images
            '.png': 'PNG Image', '.jpg': 'JPEG Image', '.jpeg': 'JPEG Image',
            '.gif': 'GIF Image', '.bmp': 'Bitmap Image', '.webp': 'WebP Image',
            '.ico': 'Icon File', '.svg': 'SVG Vector Image', '.tiff': 'TIFF Image',
            '.psd': 'Photoshop Document', '.ai': 'Adobe Illustrator File',
            # Documents
            '.pdf': 'PDF Document', '.doc': 'Word Document', '.docx': 'Word Document',
            '.xls': 'Excel Spreadsheet', '.xlsx': 'Excel Spreadsheet',
            '.ppt': 'PowerPoint Presentation', '.pptx': 'PowerPoint Presentation',
            # Audio
            '.mp3': 'MP3 Audio', '.wav': 'WAV Audio', '.ogg': 'OGG Audio',
            '.flac': 'FLAC Audio', '.m4a': 'M4A Audio',
            # Video
            '.mp4': 'MP4 Video', '.avi': 'AVI Video', '.mov': 'QuickTime Video',
            '.mkv': 'MKV Video', '.webm': 'WebM Video',
            # Archives
            '.zip': 'ZIP Archive', '.tar': 'TAR Archive', '.gz': 'GZip Archive',
            '.rar': 'RAR Archive', '.7z': '7-Zip Archive',
        }
        return descriptions.get(ext, f'{ext.upper()[1:]} File')

    def _format_size(self, size: int) -> str:
        """Format file size in human-readable format."""
        for unit in ['B', 'KB', 'MB', 'GB']:
            if size < 1024:
                return f"{size:.1f} {unit}"
            size /= 1024
        return f"{size:.1f} TB"

    def _read_folder_info(self, path: Path, max_files: int = 20) -> str:
        """Read folder structure and key files."""
        try:
            lines = [f"Folder structure of {path.name}:"]
            file_count = 0
            
            for item in sorted(path.iterdir()):
                if file_count >= max_files:
                    lines.append(f"  ... and more files")
                    break
                
                # Skip hidden files and common non-essential folders
                if item.name.startswith('.') or item.name in ('__pycache__', 'node_modules', '.git', 'venv', '.venv'):
                    continue
                
                icon = "📁" if item.is_dir() else "📄"
                size = ""
                if item.is_file():
                    size = f" ({item.stat().st_size} bytes)"
                lines.append(f"  {icon} {item.name}{size}")
                file_count += 1
            
            return "\n".join(lines)
        except Exception as e:
            return f"Error reading folder: {e}"

    def set_processing_state(self, is_processing: bool):
        """Update UI state based on processing status."""
        if is_processing:
            self.send_btn.config(state="disabled", bg="#4a5568")
            self.stop_btn.config(state="normal")
        else:
            self.send_btn.config(state="normal", bg=self.colors["accent"])
            self.stop_btn.config(state="disabled")

    def append_message(self, role: str, text: str):
        """Append a message to the chat display with bubble styling."""
        timestamp = datetime.now().strftime("%H:%M")

        if role == "user":
            self.message_count += 1
            self.chat_display.insert("end", "\n")
            self.chat_display.insert("end", f"👤 You  ", "user_header")
            self.chat_display.insert("end", f"{timestamp}\n", "timestamp")

            # Check for attachments in message
            if "[Attached File:" in text or "[Attached Folder:" in text:
                # Parse and display attachments separately
                self._display_user_message_with_attachments(text)
            else:
                self.chat_display.insert("end", f"  {text}  \n", "user_text")

        elif role == "assistant":
            self._remove_thinking_indicator()
            self.message_count += 1
            self.chat_display.insert("end", "\n")
            self.chat_display.insert("end", f"✨ Assistant  ", "assistant_header")
            self.chat_display.insert("end", f"{timestamp}\n", "timestamp")
            self._insert_formatted_text(text)

        elif role == "error":
            self.chat_display.insert("end", f"\n❌ {text}\n", "error_text")

        elif role == "system":
            self.chat_display.insert("end", f"\n{text}\n", "system_text")

        self.chat_display.see("end")

    def _remove_thinking_indicator(self):
        """Remove the 'Thinking...' indicator line if present."""
        if "⏳ Thinking..." in self.chat_display.get("1.0", "end"):
            idx = self.chat_display.search("⏳ Thinking...", "1.0", "end")
            if idx:
                line_start = self.chat_display.index(f"{idx} linestart")
                line_end = self.chat_display.index(f"{idx} lineend + 1c")
                self.chat_display.delete(line_start, line_end)

    def _display_user_message_with_attachments(self, text: str):
        """Display user message with attachments formatted nicely."""
        # Split by attachment markers
        parts = re.split(r'(\[Attached (?:File|Folder): [^\]]+\])', text)
        
        for part in parts:
            part = part.strip()
            if not part:
                continue
            
            if part.startswith("[Attached File:"):
                # Extract filename
                match = re.match(r'\[Attached File: ([^\]]+)\]', part)
                if match:
                    filename = match.group(1)
                    self.chat_display.insert("end", f"  📎 {filename}\n", "attachment")
            elif part.startswith("[Attached Folder:"):
                # Extract folder name
                match = re.match(r'\[Attached Folder: ([^\]]+)\]', part)
                if match:
                    foldername = match.group(1)
                    self.chat_display.insert("end", f"  📁 {foldername}\n", "attachment")
            elif part.startswith("```"):
                # Skip code blocks in user display (will be sent to AI)
                continue
            elif "Folder structure of" in part:
                # Skip folder structure in user display
                continue
            else:
                # Regular text
                if part:
                    self.chat_display.insert("end", f"  {part}  \n", "user_text")

    def _insert_formatted_text(self, text: str):
        """Insert text with code block + inline markdown formatting."""
        parts = re.split(r'(```(?:[a-zA-Z0-9_+-]*)\n[\s\S]*?```)', text)

        for part in parts:
            if part.startswith('```') and part.endswith('```'):
                inner = part[3:-3]
                lines = inner.split('\n', 1)
                lang = lines[0].strip() if lines else ""
                code = lines[1] if len(lines) > 1 else ""
                self._insert_code_block(lang, code)
            else:
                if part.strip():
                    self._insert_inline_markdown(part)

    def _insert_code_block(self, lang: str, code: str):
        """Insert a code block with a language label and an inline Copy button."""
        c = self.colors

        # Language label
        if lang:
            self.chat_display.insert("end", f"  {lang.upper()}  ", "code_lang")
        else:
            self.chat_display.insert("end", "  CODE  ", "code_lang")

        # Per-block Copy button (embedded so it scrolls with the content)
        copy_btn = tk.Button(
            self.chat_display, text="📋 Copy", font=("Segoe UI", 8),
            bg=c["bg_light"], fg=c["text_dim"], relief="flat", cursor="hand2",
            activebackground=c["bg_medium"], activeforeground=c["accent"],
        )
        copy_btn.config(command=lambda b=copy_btn, t=code.rstrip("\n"): self._copy_code(t, b))
        self.chat_display.window_create("end", window=copy_btn, padx=8)
        self.chat_display.insert("end", "\n")

        if code.strip():
            self.chat_display.insert("end", f"{code}\n", "code_block")

    def _copy_code(self, text: str, btn):
        """Copy a code block to the clipboard and briefly confirm on the button."""
        self.chat_display.clipboard_clear()
        self.chat_display.clipboard_append(text)
        btn.config(text="✓ Copied", fg=self.colors.get("success", "#3fb950"))
        btn.after(1200, lambda: btn.config(text="📋 Copy", fg=self.colors["text_dim"]))

    def _insert_inline_markdown(self, text: str):
        """Render a plain-text block, honouring **bold**, `inline code`, and # headings."""
        for line in text.split('\n'):
            stripped = line.strip()
            # Markdown headings (#, ##, ###)
            heading = re.match(r'^(#{1,6})\s+(.*)$', stripped)
            if heading:
                self.chat_display.insert("end", f"{heading.group(2)}\n", "heading")
                continue

            # Split the line into bold / inline-code / normal spans
            spans = re.split(r'(\*\*[^*]+\*\*|`[^`]+`)', line)
            for span in spans:
                if not span:
                    continue
                if span.startswith('**') and span.endswith('**') and len(span) > 4:
                    self.chat_display.insert("end", span[2:-2], "bold")
                elif span.startswith('`') and span.endswith('`') and len(span) > 2:
                    self.chat_display.insert("end", span[1:-1], "inline_code")
                else:
                    self.chat_display.insert("end", span, "assistant_text")
            self.chat_display.insert("end", "\n", "assistant_text")

    # ── Collapsible tool-call cards ─────────────────────────────
    def begin_tool_call(self, icon: str, title: str, details: str):
        """Insert a collapsed tool-call card; its body expands on click."""
        c = self.colors

        self.chat_display.insert("end", "\n")

        # Card container
        card = tk.Frame(self.chat_display, bg=c["border"])
        inner = tk.Frame(card, bg=c["bg_light"])
        inner.pack(fill="both", expand=True, padx=1, pady=1)

        # Header (clickable toggle)
        header = tk.Frame(inner, bg=c["bg_light"], cursor="hand2")
        header.pack(fill="x")

        arrow = tk.Label(header, text="▶", font=("Segoe UI", 9),
                        bg=c["bg_light"], fg=c["accent"], cursor="hand2")
        arrow.pack(side="left", padx=(8, 4), pady=4)

        title_lbl = tk.Label(header, text=f"{icon} {title}", font=("Segoe UI", 9, "bold"),
                            bg=c["bg_light"], fg=c["text"], cursor="hand2", anchor="w")
        title_lbl.pack(side="left", pady=4)

        status_lbl = tk.Label(header, text="⏳", font=("Segoe UI", 9),
                             bg=c["bg_light"], fg=c["text_dim"])
        status_lbl.pack(side="right", padx=8)

        # Body (hidden until expanded)
        body = tk.Frame(inner, bg=c["tool_bg"])

        tk.Label(body, text="Input", font=("Segoe UI", 8, "bold"),
                bg=c["tool_bg"], fg=c["text_dim"], anchor="w").pack(fill="x", padx=10, pady=(6, 0))
        tk.Label(body, text=details, font=("Consolas", 8), justify="left", anchor="w",
                bg=c["tool_bg"], fg="#7dd3fc", wraplength=720).pack(fill="x", padx=10, pady=(0, 4))

        result_title = tk.Label(body, text="Output", font=("Segoe UI", 8, "bold"),
                               bg=c["tool_bg"], fg=c["text_dim"], anchor="w")
        result_lbl = tk.Label(body, text="(running…)", font=("Consolas", 8), justify="left",
                             anchor="w", bg=c["tool_bg"], fg="#86efac", wraplength=720)

        state = {"shown": False}

        def toggle(_event=None):
            if state["shown"]:
                body.pack_forget()
                arrow.config(text="▶")
                state["shown"] = False
            else:
                body.pack(fill="x")
                arrow.config(text="▼")
                state["shown"] = True
            self.chat_display.see("end")

        for w in (header, arrow, title_lbl):
            w.bind("<Button-1>", toggle)

        self.chat_display.window_create("end", window=card, padx=30, pady=2)
        self.chat_display.insert("end", "\n")
        self.chat_display.see("end")

        self._active_tool_card = {
            "status": status_lbl, "result_title": result_title, "result": result_lbl,
        }

    def end_tool_call(self, result: str):
        """Fill in the result for the most recent tool card and mark its status."""
        card = self._active_tool_card
        if not card:
            return
        success = not str(result).lower().lstrip().startswith(("error", "permission error", "the user rejected"))
        card["status"].config(text="✓" if success else "✗",
                              fg=self.colors["success"] if success else self.colors["error"])

        shown_result = result if len(result) <= 2000 else result[:2000] + "\n… (truncated)"
        card["result"].config(text=shown_result or "(no output)")
        card["result_title"].pack(fill="x", padx=10, pady=(2, 0))
        card["result"].pack(fill="x", padx=10, pady=(0, 8))
        self._active_tool_card = None

    def clear_chat(self):
        """Clear all chat messages and show the welcome screen again."""
        self.chat_display.delete("1.0", "end")
        self.message_count = 0
        self._active_tool_card = None
        self.show_welcome()

    def show_welcome(self):
        """Show a friendly onboarding screen with clickable example prompts."""
        c = self.colors
        self.chat_display.insert("end", "\n\n")
        self.chat_display.insert("end", "  👋 Welcome to your AI Coding Agent\n", "welcome_title")
        self.chat_display.insert(
            "end",
            "  Connect your API key in the sidebar, then ask me to build, run, "
            "or debug anything.\n  Try one of these to get started:\n\n",
            "welcome_sub",
        )

        examples = [
            ("📂", "List the files in my current working directory"),
            ("🐍", "Write a Python script that renames all .txt files in a folder"),
            ("🐛", "Review my code for bugs and fix them"),
            ("🌐", "Search the web for the latest FastAPI release notes"),
        ]
        for icon, prompt in examples:
            btn = tk.Button(
                self.chat_display, text=f"  {icon}  {prompt}",
                font=("Segoe UI", 10), bg=c["bg_light"], fg=c["text"],
                activebackground=c["bg_medium"], activeforeground=c["accent"],
                relief="flat", cursor="hand2", anchor="w", padx=12, pady=8,
                command=lambda p=prompt: self._use_example(p),
            )
            self.chat_display.window_create("end", window=btn, padx=40, pady=4)
            self.chat_display.insert("end", "\n")

        self.chat_display.insert("end", "\n  💡 Tip: select any reply with the mouse and press "
                                        "Ctrl+C (or right-click) to copy it.\n", "welcome_hint")

    def _use_example(self, prompt: str):
        """Fill the input box with an example prompt and focus it."""
        self.user_input.delete("1.0", "end")
        self.user_input.config(fg=self.colors["text"])
        self._has_placeholder = False
        self.user_input.insert("1.0", prompt)
        self._auto_resize()
        self.user_input.focus_set()
