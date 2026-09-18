"""
Private API configuration for the desktop GUI.

These values are compiled into any executable you distribute. Anyone who can
access the source or executable may be able to recover them.
"""

# Paste the real values between the quotes. Do not add extra spaces.
ANTHROPIC_API_KEY = ""
ANTHROPIC_ENDPOINT = "https://70339-mfmhevvj-eastus2.services.ai.azure.com/anthropic/"


def get_api_key() -> str:
    """Return the API key embedded in this backend."""
    return ANTHROPIC_API_KEY.strip()


def get_endpoint() -> str:
    """Return the endpoint URL embedded in this backend."""
    return ANTHROPIC_ENDPOINT.strip()
