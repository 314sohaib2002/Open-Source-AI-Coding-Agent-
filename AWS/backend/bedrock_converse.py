"""Provider-neutral Amazon Bedrock Converse adapter for AgentCore.

AgentCore uses the Anthropic Messages response shape internally. This adapter
translates that small interface to Bedrock Converse so non-Anthropic providers
(including OpenAI models exposed by Bedrock) can use the same chat and tools.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional

import boto3

from .config import BedrockCredentials
from .models import resolve_inference_profile


@dataclass
class ConverseUsage:
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass
class ConverseBlock:
    type: str
    text: str = ""
    id: str = ""
    name: str = ""
    input: Optional[Dict[str, Any]] = None

    def model_dump(self) -> Dict[str, Any]:
        if self.type == "text":
            return {"type": "text", "text": self.text}
        if self.type == "tool_use":
            return {
                "type": "tool_use",
                "id": self.id,
                "name": self.name,
                "input": self.input or {},
            }
        return {"type": self.type}


@dataclass
class ConverseResponse:
    content: List[ConverseBlock]
    stop_reason: str
    usage: ConverseUsage


class _CompletedStream:
    """Context-manager facade matching anthropic.messages.stream()."""

    def __init__(self, create):
        self._create = create
        self._response = None

    def __enter__(self):
        self._response = self._create()
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def get_final_message(self) -> ConverseResponse:
        return self._response


class _ConverseMessages:
    def __init__(self, owner: "BedrockConverseClient"):
        self._owner = owner

    def create(self, **request_args) -> ConverseResponse:
        return self._owner._create_message(request_args)

    def stream(self, **request_args) -> _CompletedStream:
        # AgentCore consumes only the final assembled response, so Converse's
        # ordinary request is sufficient and avoids requiring the stream action.
        return _CompletedStream(lambda: self.create(**request_args))


class BedrockConverseClient:
    """Expose a Messages-like client backed by boto3 Bedrock Converse."""

    def __init__(self, credentials: BedrockCredentials, log=None):
        credentials.validate()
        self.credentials = credentials
        self.log = log or (lambda _message: None)
        self.runtime = boto3.client(
            "bedrock-runtime",
            region_name=credentials.region,
            aws_access_key_id=credentials.access_key,
            aws_secret_access_key=credentials.secret_key,
        )
        self.messages = _ConverseMessages(self)
        self._resolved_models: Dict[str, str] = {}

    def _resolve_model(self, model_id: str) -> str:
        if model_id not in self._resolved_models:
            resolved = resolve_inference_profile(self.credentials, model_id)
            self._resolved_models[model_id] = resolved
            if resolved != model_id:
                self.log(f"Using Bedrock inference profile {resolved} for {model_id}")
        return self._resolved_models[model_id]

    @staticmethod
    def _text_content(value: Any) -> List[Dict[str, str]]:
        if isinstance(value, list):
            output = []
            for item in value:
                if isinstance(item, dict) and "text" in item:
                    output.append({"text": str(item["text"])})
                elif isinstance(item, str):
                    output.append({"text": item})
            return output or [{"text": ""}]
        return [{"text": str(value or "")}]

    @classmethod
    def _content_block(cls, block: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(block, dict):
            block_type = getattr(block, "type", "")
            if block_type == "text":
                return {"text": str(getattr(block, "text", ""))}
            if block_type == "tool_use":
                return {
                    "toolUse": {
                        "toolUseId": str(getattr(block, "id", "")),
                        "name": str(getattr(block, "name", "")),
                        "input": getattr(block, "input", {}) or {},
                    }
                }
            return None

        block_type = block.get("type")
        if block_type == "text":
            return {"text": str(block.get("text", ""))}
        if block_type == "image":
            source = block.get("source") or {}
            media_type = str(source.get("media_type", "image/png"))
            image_format = media_type.rsplit("/", 1)[-1].replace("jpg", "jpeg")
            try:
                image_bytes = base64.b64decode(source.get("data", ""), validate=True)
            except Exception as exc:
                raise ValueError("An attached image contains invalid base64 data.") from exc
            return {"image": {"format": image_format, "source": {"bytes": image_bytes}}}
        if block_type == "tool_use":
            return {
                "toolUse": {
                    "toolUseId": str(block.get("id", "")),
                    "name": str(block.get("name", "")),
                    "input": block.get("input") or {},
                }
            }
        if block_type == "tool_result":
            result = {
                "toolUseId": str(block.get("tool_use_id", "")),
                "content": cls._text_content(block.get("content", "")),
            }
            if "is_error" in block:
                result["status"] = "error" if block.get("is_error") else "success"
            return {"toolResult": result}
        return None

    @classmethod
    def _messages(cls, messages: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
        output = []
        for message in messages:
            role = message.get("role")
            if role not in {"user", "assistant"}:
                continue
            raw_content = message.get("content", [])
            if isinstance(raw_content, str):
                content = [{"text": raw_content}]
            else:
                content = [
                    converted
                    for block in (raw_content or [])
                    if (converted := cls._content_block(block)) is not None
                ]
            if content:
                output.append({"role": role, "content": content})
        return output

    @staticmethod
    def _tools(tools: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
        specs = []
        for tool in tools or []:
            specs.append(
                {
                    "toolSpec": {
                        "name": tool["name"],
                        "description": tool.get("description", ""),
                        "inputSchema": {"json": tool.get("input_schema", {})},
                    }
                }
            )
        return {"tools": specs}

    def _create_message(self, request_args: Dict[str, Any]) -> ConverseResponse:
        model_id = self._resolve_model(str(request_args["model"]))
        system = [
            {"text": str(block.get("text", ""))}
            for block in request_args.get("system", [])
            if isinstance(block, dict) and block.get("text") is not None
        ]
        inference_config: Dict[str, Any] = {
            "maxTokens": int(request_args.get("max_tokens", 4096)),
        }
        if "temperature" in request_args:
            inference_config["temperature"] = float(request_args["temperature"])

        converse_args: Dict[str, Any] = {
            "modelId": model_id,
            "messages": self._messages(request_args.get("messages", [])),
            "inferenceConfig": inference_config,
        }
        if system:
            converse_args["system"] = system
        if request_args.get("tools"):
            converse_args["toolConfig"] = self._tools(request_args["tools"])

        raw = self.runtime.converse(**converse_args)
        blocks = []
        for block in raw.get("output", {}).get("message", {}).get("content", []):
            if "text" in block:
                blocks.append(ConverseBlock(type="text", text=str(block["text"])))
            elif "toolUse" in block:
                tool = block["toolUse"]
                blocks.append(
                    ConverseBlock(
                        type="tool_use",
                        id=str(tool.get("toolUseId", "")),
                        name=str(tool.get("name", "")),
                        input=tool.get("input") or {},
                    )
                )

        usage = raw.get("usage") or {}
        return ConverseResponse(
            content=blocks,
            stop_reason=str(raw.get("stopReason", "end_turn")),
            usage=ConverseUsage(
                input_tokens=int(usage.get("inputTokens", 0)),
                output_tokens=int(usage.get("outputTokens", 0)),
            ),
        )
