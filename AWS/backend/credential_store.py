"""Secure local persistence for the explicit AWS key pair.

The encrypted file can only be decrypted by the same Windows user account on
the same machine. No plaintext credential is written to disk or browser
storage.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

from .config import BedrockCredentials


_ENTROPY = b"OpenSourceAICodingAgent/AWS/credentials/v1"
_DESCRIPTION = "AI Coding Agent AWS credentials"


class SecureCredentialStore:
    """Store a Bedrock key pair using the current Windows user's DPAPI key."""

    def __init__(self, path: Path):
        self.path = Path(path)

    @staticmethod
    def _win32crypt():
        try:
            import win32crypt
        except ImportError as exc:
            raise RuntimeError(
                "Secure credential persistence requires pywin32 on Windows."
            ) from exc
        return win32crypt

    def save(self, credentials: BedrockCredentials) -> None:
        credentials.validate()
        payload = json.dumps(
            {
                "access_key": credentials.access_key,
                "secret_key": credentials.secret_key,
                "region": credentials.region,
            },
            separators=(",", ":"),
        ).encode("utf-8")
        protected = self._win32crypt().CryptProtectData(
            payload,
            _DESCRIPTION,
            _ENTROPY,
            None,
            None,
            0,
        )
        # pywin32 releases differ: current versions return bytes directly,
        # while older builds returned (description, bytes).
        encrypted = protected[1] if isinstance(protected, tuple) else protected
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        try:
            temporary.write_bytes(encrypted)
            os.replace(temporary, self.path)
        finally:
            if temporary.exists():
                temporary.unlink()

    def load(self) -> Optional[BedrockCredentials]:
        if not self.path.is_file():
            return None
        try:
            encrypted = self.path.read_bytes()
            payload = self._win32crypt().CryptUnprotectData(
                encrypted,
                _ENTROPY,
                None,
                None,
                0,
            )[1]
            values = json.loads(payload.decode("utf-8"))
            return BedrockCredentials.from_values(
                access_key=values.get("access_key", ""),
                secret_key=values.get("secret_key", ""),
                region=values.get("region", ""),
            )
        except Exception as exc:
            raise RuntimeError("Saved AWS credentials could not be decrypted.") from exc

    def clear(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
