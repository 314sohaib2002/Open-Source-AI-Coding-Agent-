"""
Model Configuration Presets
"""

from typing import Dict, Any

ModelPreset = Dict[str, Any]

MODEL_PRESETS: Dict[str, ModelPreset] = {
    "Claude Opus 4.8 (Latest)": {
        "provider": "anthropic",
        "model": "claude-opus-4-8",
        "max_tokens": 32000,
        "temperature": 1,
    },
    "Claude Sonnet 4.6": {
        "provider": "anthropic",
        "model": "claude-sonnet-4-6",
        "max_tokens": 16000,
        "temperature": 1,
    },
    "Claude Haiku 4.5 (Fast)": {
        "provider": "anthropic",
        "model": "claude-haiku-4-5-20251001",
        "max_tokens": 8192,
        "temperature": 1,
    },
    "Claude Opus 4 (7)": {
        "provider": "anthropic",
        "model": "claude-opus-4-7",
        "max_tokens": 20000,
        "temperature": 1,
    },
    "Custom Model": {
        "provider": "anthropic",
        "model": "",
        "max_tokens": 8192,
        "temperature": 1,
    },
}

# The preset whose values pre-fill the Model / Max Tokens / Temperature fields on launch.
DEFAULT_PRESET = "Claude Sonnet 4.6"
