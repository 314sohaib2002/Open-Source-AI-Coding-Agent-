"""
Model Configuration Presets
"""

from typing import Dict, Any

ModelPreset = Dict[str, Any]

# This desktop application is intentionally pinned to one model ID.
FIXED_MODEL = "claude-sonnet-5"

MODEL_PRESETS: Dict[str, ModelPreset] = {
    "Claude Sonnet 5": {
        "provider": "anthropic",
        "model": FIXED_MODEL,
        "max_tokens": 16000,
        "temperature": 0.2,
    },
}

# The preset whose values pre-fill the Model / Max Tokens / Temperature fields on launch.
DEFAULT_PRESET = "Claude Sonnet 5"
