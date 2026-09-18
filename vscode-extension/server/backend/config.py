"""
Configuration - Environment and settings management
"""

import os
from pathlib import Path

# Try to use python-dotenv if available, else simple fallback
try:
    from dotenv import load_dotenv
    _DOTENV_AVAILABLE = True
except ImportError:
    _DOTENV_AVAILABLE = False


def _simple_load_dotenv(env_path):
    """Fallback .env loader if python-dotenv is not installed."""
    if not env_path.exists():
        return
    with open(env_path, 'r') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            if '=' in line:
                key, value = line.split('=', 1)
                key = key.strip()
                value = value.strip()
                # Remove surrounding quotes if present
                if (value.startswith('"') and value.endswith('"')) or \
                   (value.startswith("'") and value.endswith("'")):
                    value = value[1:-1]
                os.environ.setdefault(key, value)


def load_env():
    """Load environment variables from .env file."""
    # Look for .env in current directory and parent directories
    search_paths = [
        Path.cwd() / '.env',
        Path(__file__).parent.parent / '.env',  # Project root
    ]
    
    for env_path in search_paths:
        if env_path.exists():
            if _DOTENV_AVAILABLE:
                load_dotenv(env_path)
            else:
                _simple_load_dotenv(env_path)
            return True
    return False


# Load on import
load_env()


def get_api_key() -> str:
    """Get Anthropic API key from environment."""
    return os.environ.get('ANTHROPIC_API_KEY', 'E3OFTDwsDmcGGO0sKksRcbZt8k0rm5dAiYh0BGqok2uTkoV2dzH7JQQJ99BIACHYHv6XJ3w3AAAAACOGTX30')


def get_endpoint() -> str:
    """Get Anthropic endpoint URL from environment."""
    return os.environ.get('ANTHROPIC_ENDPOINT', 'https://70339-mfmhevvj-eastus2.services.ai.azure.com/anthropic/')
