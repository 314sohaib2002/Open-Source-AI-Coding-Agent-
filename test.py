"""Minimal live LLM probe using credentials and model settings from .env.

This intentionally exercises one plain model call without the coding-agent
tools. Nothing is copied from .env into source code or printed to stdout.

Usage:
    python test.py
    python test.py --model us.anthropic.claude-sonnet-4-20250514-v1:0
"""

from __future__ import annotations

import argparse
import os
import ssl
from pathlib import Path

import anthropic
import httpx
from dotenv import load_dotenv


ROOT = Path(__file__).resolve().parent


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is missing from .env")
    return value


def _http_client() -> httpx.Client:
    verify_setting = os.getenv("VERIFY_SSL", "true").strip().lower()
    if verify_setting in {"0", "false", "no", "off"}:
        return httpx.Client(verify=False)
    ca_bundle = os.getenv("AWS_CA_BUNDLE", "").strip()
    if ca_bundle:
        context = ssl.create_default_context()
        context.load_verify_locations(cafile=ca_bundle)
        return httpx.Client(verify=context)
    return httpx.Client()


def invoke(model: str, prompt: str) -> str:
    access_key = _required("AWS_ACCESS_KEY_ID")
    secret_key = _required("AWS_SECRET_ACCESS_KEY")
    region = (
        os.getenv("BEDROCK_REGION")
        or os.getenv("AWS_REGION")
        or os.getenv("AWS_DEFAULT_REGION")
        or "us-east-1"
    ).strip()

    with anthropic.AnthropicBedrock(
        aws_access_key=access_key,
        aws_secret_key=secret_key,
        aws_region=region,
        http_client=_http_client(),
    ) as client:
        response = client.messages.create(
            model=model,
            max_tokens=128,
            temperature=0,
            messages=[{"role": "user", "content": prompt}],
        )

    text = "".join(
        block.text for block in response.content if getattr(block, "type", "") == "text"
    ).strip()
    usage = getattr(response, "usage", None)
    print(f"MODEL={model}")
    print(f"REGION={region}")
    print(f"INPUT_TOKENS={getattr(usage, 'input_tokens', 0)}")
    print(f"OUTPUT_TOKENS={getattr(usage, 'output_tokens', 0)}")
    print("RESPONSE:")
    print(text)
    return text


def main() -> None:
    load_dotenv(ROOT / ".env", override=False)
    parser = argparse.ArgumentParser(description="Test one AWS Bedrock LLM call from .env")
    parser.add_argument("--model", default=os.getenv("BEDROCK_MODEL_ID", "").strip())
    parser.add_argument("--prompt", default="Reply with exactly: BEDROCK_TEST_OK")
    args = parser.parse_args()
    if not args.model:
        raise RuntimeError("BEDROCK_MODEL_ID is missing from .env; pass --model explicitly")
    invoke(args.model, args.prompt)


if __name__ == "__main__":
    main()
