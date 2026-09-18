"""AWS Bedrock configuration helpers.

Credentials are deliberately supplied at runtime. Do not put access keys in
this module: the localhost UI passes an explicit access-key/secret-key pair to
the AWS SDK. Secure persistence is handled separately by Windows DPAPI.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Dict

import anthropic


DEFAULT_AWS_REGION = os.getenv("AWS_REGION", os.getenv("AWS_DEFAULT_REGION", "us-east-1"))
DEFAULT_BEDROCK_MODEL = os.getenv(
    "BEDROCK_MODEL_ID",
    "global.anthropic.claude-sonnet-4-5-20250929-v1:0",
)

_REGION_RE = re.compile(r"^[a-z]{2}(?:-gov)?-[a-z0-9-]+-\d$")


@dataclass(frozen=True)
class BedrockCredentials:
    """Validated connection values for :class:`anthropic.AnthropicBedrock`."""

    access_key: str = ""
    secret_key: str = ""
    region: str = DEFAULT_AWS_REGION

    @classmethod
    def from_values(
        cls,
        *,
        access_key: str = "",
        secret_key: str = "",
        region: str = "",
    ) -> "BedrockCredentials":
        values = cls(
            access_key=(access_key or "").strip(),
            secret_key=(secret_key or "").strip(),
            region=(region or DEFAULT_AWS_REGION).strip(),
        )
        values.validate()
        return values

    def validate(self) -> None:
        if not self.access_key or not self.secret_key:
            raise ValueError("AWS access key and secret access key are both required.")
        if not _REGION_RE.fullmatch(self.region):
            raise ValueError("Enter a valid AWS region such as us-east-1.")

    def client_kwargs(self) -> Dict[str, str]:
        """Return SDK kwargs without inventing or logging credential values."""
        return {
            "aws_region": self.region,
            "aws_access_key": self.access_key,
            "aws_secret_key": self.secret_key,
        }


def create_bedrock_client(credentials: BedrockCredentials) -> anthropic.AnthropicBedrock:
    """Create an Anthropic Bedrock client from already-validated values."""
    credentials.validate()
    return anthropic.AnthropicBedrock(**credentials.client_kwargs())


def get_aws_region() -> str:
    """Compatibility accessor used by launchers and tests."""
    return DEFAULT_AWS_REGION


def get_bedrock_model() -> str:
    """Return the configurable default Bedrock inference profile/model ID."""
    return DEFAULT_BEDROCK_MODEL
