"""
UI Styles and Theme Configuration - GitHub-inspired Dark & Light themes.
"""

from tkinter import ttk


class AppStyles:
    """Manages application themes and ttk styles. Supports live theme switching."""

    # Each theme MUST define the same set of keys so colours can be remapped 1:1.
    THEMES = {
        "Dark": {
            "bg_dark": "#0d1117",      # GitHub dark background
            "bg_medium": "#161b22",    # Slightly lighter
            "bg_light": "#21262d",     # Input/card backgrounds

            "accent": "#58a6ff",       # GitHub blue
            "accent_hover": "#79c0ff",
            "accent_dim": "#388bfd",

            "text": "#c9d1d9",         # Primary text
            "text_dim": "#8b949e",     # Muted text
            "text_bright": "#f0f6fc",  # Bright text

            "user_msg": "#1f3a5f",
            "assistant_msg": "#1c2128",
            "tool_bg": "#0d1117",

            "success": "#3fb950",
            "error": "#f85149",
            "warning": "#d29922",
            "info": "#58a6ff",

            "border": "#30363d",
            "border_light": "#484f58",

            "sidebar_bg": "#0d1117",
            "sidebar_hover": "#1c2128",

            "session_active": "#238636",
            "session_inactive": "#484f58",
        },
        "Light": {
            "bg_dark": "#ffffff",      # Page background
            "bg_medium": "#f0f3f6",    # Top/side bars
            "bg_light": "#eaeef2",     # Input/card backgrounds

            "accent": "#0969da",       # GitHub light blue
            "accent_hover": "#218bff",
            "accent_dim": "#0a5cc7",

            "text": "#1f2328",         # Primary text
            "text_dim": "#57606a",     # Muted text
            "text_bright": "#0d1117",  # Strong text

            "user_msg": "#ddf4ff",
            "assistant_msg": "#f6f8fa",
            "tool_bg": "#f6f8fa",

            "success": "#1a7f37",
            "error": "#cf222e",
            "warning": "#9a6700",
            "info": "#0969da",

            "border": "#d0d7de",
            "border_light": "#afb8c1",

            "sidebar_bg": "#f6f8fa",
            "sidebar_hover": "#eaeef2",

            "session_active": "#1a7f37",
            "session_inactive": "#afb8c1",
        },
    }

    def __init__(self, theme: str = "Dark", accent: str = None):
        self.theme_name = theme if theme in self.THEMES else "Dark"
        self.colors = self.build_palette(self.theme_name, accent)

    @classmethod
    def build_palette(cls, theme: str, accent: str = None) -> dict:
        """Return a fresh colour dict for a theme, with an optional accent override."""
        base = dict(cls.THEMES.get(theme, cls.THEMES["Dark"]))
        if accent:
            base["accent"] = accent
            base["accent_hover"] = accent
            base["accent_dim"] = accent
            base["info"] = accent
        return base

    def setup_styles(self):
        """Configure the ttk styles actually used by the app (the model combobox)."""
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        c = self.colors

        # The model-preset dropdown is the only ttk widget in the UI.
        style.configure("Dark.TCombobox",
                       fieldbackground=c["bg_light"], foreground=c["text"],
                       background=c["bg_light"], arrowcolor=c["accent"],
                       bordercolor=c["border"], borderwidth=0, padding=4)
        style.map("Dark.TCombobox",
                 fieldbackground=[("readonly", c["bg_light"])],
                 selectbackground=[("readonly", c["bg_light"])],
                 selectforeground=[("readonly", c["text"])])

        return style
