"""
Backend package for AI Coding Agent Assistant
"""

from .mcp_tools import MCP_TOOLS
from .tool_executor import MCPToolExecutor
from .agent_core import AgentCore
from .models import (
    MODEL_PRESETS,
    DEFAULT_PRESET,
    MODEL_OPTIONS,
    discover_model_options,
    resolve_inference_profile,
)
from .bedrock_converse import BedrockConverseClient
from .credential_store import SecureCredentialStore
from .config import (
    BedrockCredentials,
    DEFAULT_AWS_REGION,
    DEFAULT_BEDROCK_MODEL,
    create_bedrock_client,
    get_aws_region,
    get_bedrock_model,
)
from .database import Database, get_database

__version__ = "1.0.0"
APP_NAME = "AI Coding Agent"
APP_TAGLINE = "Your local AI pair-programmer — code, run, and fix, all in one place."

__all__ = [
    'MCP_TOOLS', 'MCPToolExecutor', 'AgentCore', 'MODEL_PRESETS', 'DEFAULT_PRESET',
    'MODEL_OPTIONS', 'discover_model_options', 'resolve_inference_profile',
    'BedrockConverseClient', 'SecureCredentialStore',
    'BedrockCredentials', 'DEFAULT_AWS_REGION', 'DEFAULT_BEDROCK_MODEL',
    'create_bedrock_client', 'get_aws_region', 'get_bedrock_model',
    'Database', 'get_database',
    '__version__', 'APP_NAME', 'APP_TAGLINE',
]
