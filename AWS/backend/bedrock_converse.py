"""Provider-neutral Amazon Bedrock Converse adapter for AgentCore.

AgentCore uses the Anthropic Messages response shape internally. This adapter
translates that small interface to Bedrock Converse so non-Anthropic providers
(including OpenAI models exposed by Bedrock) can use the same chat and tools.
"""

from __future__ import annotations

import base64
import json
import threading
from dataclasses import dataclass
from typing import Any, Dict, Iterable, Iterator, List, Optional

import boto3
from botocore.config import Config as BotocoreConfig

from .config import BedrockCredentials
from .models import resolve_inference_profile


# botocore defaults to a 60-second read timeout and no adaptive retry mode. A
# long agent turn streams for minutes, so the default aborts generation with
# "Read timeout on endpoint URL". Adaptive retries also absorb Bedrock
# on-demand ThrottlingExceptions instead of failing the turn.
_RUNTIME_CONFIG = BotocoreConfig(
    connect_timeout=10,
    read_timeout=900,
    retries={"max_attempts": 4, "mode": "adaptive"},
    tcp_keepalive=True,
    max_pool_connections=20,
    user_agent_extra="aws-coding-agent-localhost",
)


@dataclass
class ConverseUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0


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


class _ConverseStream:
    """Translate Bedrock ``converse_stream`` events to the Messages stream API."""

    def __init__(self, owner: "BedrockConverseClient", request_args: Dict[str, Any]):
        self._owner = owner
        self._request_args = request_args
        self._event_stream = None
        self._events = None
        self._blocks: Dict[int, Dict[str, Any]] = {}
        self._stop_reason = "end_turn"
        self._usage = ConverseUsage()
        self._finished = False

    def __enter__(self):
        raw = self._owner._call_with_cache_fallback(
            self._owner.runtime.converse_stream, self._request_args
        )
        self._event_stream = raw.get("stream")
        self._events = iter(self._event_stream or [])
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()
        return False

    def close(self) -> None:
        close = getattr(self._event_stream, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass

    @property
    def text_stream(self) -> Iterator[str]:
        return self._consume_events()

    def _block(self, index: int, block_type: str) -> Dict[str, Any]:
        return self._blocks.setdefault(index, {"type": block_type, "text": ""})

    def _consume_events(self) -> Iterator[str]:
        if self._finished or self._events is None:
            return
        for event in self._events:
            if "contentBlockStart" in event:
                payload = event["contentBlockStart"]
                index = int(payload.get("contentBlockIndex", len(self._blocks)))
                tool = (payload.get("start") or {}).get("toolUse")
                if tool:
                    self._blocks[index] = {
                        "type": "tool_use",
                        "id": str(tool.get("toolUseId", "")),
                        "name": str(tool.get("name", "")),
                        "input_json": "",
                    }
            elif "contentBlockDelta" in event:
                payload = event["contentBlockDelta"]
                index = int(payload.get("contentBlockIndex", len(self._blocks)))
                delta = payload.get("delta") or {}
                if "text" in delta:
                    text = str(delta.get("text", ""))
                    self._block(index, "text")["text"] += text
                    if text:
                        yield text
                elif "toolUse" in delta:
                    block = self._blocks.setdefault(
                        index,
                        {"type": "tool_use", "id": "", "name": "", "input_json": ""},
                    )
                    block["input_json"] += str((delta.get("toolUse") or {}).get("input", ""))
            elif "messageStop" in event:
                self._stop_reason = str(
                    event["messageStop"].get("stopReason", "end_turn")
                )
            elif "metadata" in event:
                usage = (event["metadata"] or {}).get("usage") or {}
                self._usage = ConverseUsage(
                    input_tokens=int(usage.get("inputTokens", 0) or 0),
                    output_tokens=int(usage.get("outputTokens", 0) or 0),
                    cache_read_input_tokens=int(
                        usage.get("cacheReadInputTokens", 0) or 0
                    ),
                    cache_creation_input_tokens=int(
                        usage.get("cacheWriteInputTokens", 0) or 0
                    ),
                )
            else:
                error_key = next(
                    (key for key in event if key.lower().endswith("exception")),
                    None,
                )
                if error_key:
                    payload = event.get(error_key) or {}
                    detail = payload.get("message") if isinstance(payload, dict) else payload
                    raise RuntimeError(
                        f"Bedrock response stream failed ({error_key}): {detail or 'unknown error'}"
                    )
        self._finished = True

    def get_final_message(self) -> ConverseResponse:
        # ``AgentCore`` may either consume text_stream first or ask directly for
        # the final object. Drain whatever events remain in both cases.
        for _text in self._consume_events():
            pass
        blocks = []
        for _index, block in sorted(self._blocks.items()):
            if block["type"] == "text":
                blocks.append(ConverseBlock(type="text", text=block.get("text", "")))
                continue
            raw_input = block.get("input_json", "")
            try:
                tool_input = json.loads(raw_input) if raw_input else {}
            except json.JSONDecodeError as exc:
                raise ValueError("Bedrock streamed invalid JSON for a tool call.") from exc
            blocks.append(
                ConverseBlock(
                    type="tool_use",
                    id=block.get("id", ""),
                    name=block.get("name", ""),
                    input=tool_input,
                )
            )
        return ConverseResponse(blocks, self._stop_reason, self._usage)


class _ConverseMessages:
    def __init__(self, owner: "BedrockConverseClient"):
        self._owner = owner

    def create(self, **request_args) -> ConverseResponse:
        return self._owner._create_message(request_args)

    def stream(self, **request_args) -> _ConverseStream:
        return _ConverseStream(self._owner, request_args)


class BedrockConverseClient:
    """Expose a Messages-like client backed by boto3 Bedrock Converse."""

    def __init__(self, credentials: BedrockCredentials, log=None, model_options=None):
        credentials.validate()
        self.credentials = credentials
        self.log = log or (lambda _message: None)
        self.runtime = boto3.client(
            "bedrock-runtime",
            region_name=credentials.region,
            aws_access_key_id=credentials.access_key,
            aws_secret_access_key=credentials.secret_key,
            config=_RUNTIME_CONFIG,
        )
        self.messages = _ConverseMessages(self)
        self._model_lock = threading.Lock()
        self._resolved_models: Dict[str, str] = {}
        self._known_direct_models = set()
        self._profiles_by_source: Dict[str, List[str]] = {}
        # Models that rejected a cachePoint. Prompt caching is model-specific, so
        # the rejection is remembered instead of being re-paid on every turn.
        self._no_cache_models: set = set()
        self.set_model_options(model_options or [])

    def set_model_options(self, options: Iterable[Dict[str, Any]]) -> None:
        """Reuse the connection-time model catalog for profile resolution."""
        known_direct = set()
        profiles_by_source: Dict[str, List[str]] = {}
        for option in options:
            option_id = str(option.get("id") or "")
            sources = [str(value) for value in option.get("sourceModelIds", [])]
            if not option_id:
                continue
            if sources:
                for source in sources:
                    profiles_by_source.setdefault(source, []).append(option_id)
            else:
                known_direct.add(option_id)
        with self._model_lock:
            self._known_direct_models = known_direct
            self._profiles_by_source = profiles_by_source
            self._resolved_models.clear()

    def _catalog_resolution(self, model_id: str) -> Optional[str]:
        matches = self._profiles_by_source.get(model_id, [])
        if matches:
            region_group = self.credentials.region.split("-", 1)[0] + "."
            return next(
                (item for item in matches if item.startswith("global.")),
                next((item for item in matches if item.startswith(region_group)), matches[0]),
            )
        return model_id if model_id in self._known_direct_models else None

    def _resolve_model(self, model_id: str) -> str:
        with self._model_lock:
            if model_id not in self._resolved_models:
                resolved = self._catalog_resolution(model_id)
                if resolved is None:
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

    @staticmethod
    def _cache_point(block: Any) -> Optional[Dict[str, Any]]:
        """Translate an Anthropic ``cache_control`` marker to a Converse cachePoint.

        Converse expresses prompt caching as a separate ``{"cachePoint": ...}``
        entry that follows the content it should cache. Dropping the marker (the
        previous behaviour) silently disabled prompt caching on this path, so
        every tool turn re-processed the whole system prompt and transcript.
        """
        if not isinstance(block, dict):
            return None
        control = block.get("cache_control")
        if not isinstance(control, dict):
            return None
        point: Dict[str, Any] = {"type": "default"}
        ttl = control.get("ttl")
        if ttl in {"5m", "1h"}:
            point["ttl"] = ttl
        return {"cachePoint": point}

    @classmethod
    def _messages(
        cls, messages: Iterable[Dict[str, Any]], use_cache: bool = True
    ) -> List[Dict[str, Any]]:
        output = []
        for message in messages:
            role = message.get("role")
            if role not in {"user", "assistant"}:
                continue
            raw_content = message.get("content", [])
            if isinstance(raw_content, str):
                content = [{"text": raw_content}]
            else:
                content = []
                for block in (raw_content or []):
                    converted = cls._content_block(block)
                    if converted is None:
                        continue
                    content.append(converted)
                    if not use_cache:
                        continue
                    cache_point = cls._cache_point(block)
                    if cache_point is not None:
                        content.append(cache_point)
            if content:
                output.append({"role": role, "content": content})
        return output

    @classmethod
    def _tools(
        cls, tools: Iterable[Dict[str, Any]], use_cache: bool = True
    ) -> Dict[str, Any]:
        specs: List[Dict[str, Any]] = []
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
            if not use_cache:
                continue
            cache_point = cls._cache_point(tool)
            if cache_point is not None:
                specs.append(cache_point)
        return {"tools": specs}

    def _converse_args(
        self, request_args: Dict[str, Any], use_cache: bool = True
    ) -> Dict[str, Any]:
        model_id = self._resolve_model(str(request_args["model"]))
        system: List[Dict[str, Any]] = []
        for block in request_args.get("system", []):
            if not isinstance(block, dict) or block.get("text") is None:
                continue
            system.append({"text": str(block.get("text", ""))})
            if not use_cache:
                continue
            cache_point = self._cache_point(block)
            if cache_point is not None:
                system.append(cache_point)
        inference_config: Dict[str, Any] = {
            "maxTokens": int(request_args.get("max_tokens", 4096)),
        }
        if "temperature" in request_args:
            inference_config["temperature"] = float(request_args["temperature"])

        converse_args: Dict[str, Any] = {
            "modelId": model_id,
            "messages": self._messages(request_args.get("messages", []), use_cache),
            "inferenceConfig": inference_config,
        }
        if system:
            converse_args["system"] = system
        if request_args.get("tools"):
            converse_args["toolConfig"] = self._tools(request_args["tools"], use_cache)
        return converse_args

    @staticmethod
    def _is_cache_error(message: str) -> bool:
        """Identify a provider rejection caused by the ``cachePoint`` block.

        Prompt-caching support is model-specific, and on some Bedrock models it
        is also position-specific (a cachePoint that follows a reasoning block
        is rejected). The match deliberately stays narrow: a message that does
        not mention the cache block is re-raised, so an unrelated
        ValidationException is never silently retried as a caching problem.
        """
        lowered = (message or "").lower()
        if "cachepoint" in lowered or "cache point" in lowered:
            return True
        return "cache" in lowered and any(
            hint in lowered
            for hint in ("not support", "unsupported", "invalid", "not enabled")
        )

    def _call_with_cache_fallback(self, operation, request_args: Dict[str, Any]):
        """Invoke a Converse operation, retrying once without prompt caching.

        ``operation`` is ``runtime.converse`` or ``runtime.converse_stream``.
        A model that rejects a cachePoint is remembered, so the failed first
        attempt is paid once per client instead of on every turn.
        """
        model_key = self._resolve_model(str(request_args["model"]))
        use_cache = model_key not in self._no_cache_models
        try:
            return operation(**self._converse_args(request_args, use_cache))
        except Exception as exc:
            if not use_cache or not self._is_cache_error(str(exc)):
                raise
            self._no_cache_models.add(model_key)
            self.log(
                f"Prompt caching disabled for {model_key}: "
                "Bedrock rejected the cachePoint block."
            )
            return operation(**self._converse_args(request_args, False))

    def _create_message(self, request_args: Dict[str, Any]) -> ConverseResponse:
        raw = self._call_with_cache_fallback(self.runtime.converse, request_args)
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
                input_tokens=int(usage.get("inputTokens", 0) or 0),
                output_tokens=int(usage.get("outputTokens", 0) or 0),
                cache_read_input_tokens=int(
                    usage.get("cacheReadInputTokens", 0) or 0
                ),
                cache_creation_input_tokens=int(
                    usage.get("cacheWriteInputTokens", 0) or 0
                ),
            ),
        )
