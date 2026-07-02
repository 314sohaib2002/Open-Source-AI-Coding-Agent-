"""
Backend package for AI Coding Agent Assistant
"""

from .mcp_tools import MCP_TOOLS
from .tool_executor import MCPToolExecutor
from .agent_core import AgentCore
from .models import MODEL_PRESETS, DEFAULT_PRESET
from .config import get_api_key, get_endpoint
from .database import Database, get_database

__version__ = "1.0.0"
APP_NAME = "AI Coding Agent"
APP_TAGLINE = "Your local AI pair-programmer — code, run, and fix, all in one place."

__all__ = [
    'MCP_TOOLS', 'MCPToolExecutor', 'AgentCore', 'MODEL_PRESETS', 'DEFAULT_PRESET',
    'get_api_key', 'get_endpoint', 'Database', 'get_database',
    '__version__', 'APP_NAME', 'APP_TAGLINE',
]
