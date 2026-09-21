import json
import re
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
import pytest

from AWS.backend.agent_core import AgentCore, SYSTEM_PROMPT, build_environment_block
from AWS.backend.bedrock_converse import BedrockConverseClient
from AWS.backend.config import BedrockCredentials, create_bedrock_client
from AWS.backend.credential_store import SecureCredentialStore
from AWS.backend.mcp_tools import MCP_TOOLS
from AWS.backend.models import MODEL_OPTIONS
from AWS.backend.tool_executor import MCPToolExecutor
from AWS.web_server import (
    WebAgentSession,
    _friendly_agent_error,
    _line_change_counts,
    _safe_session_id,
    _validated_session_id,
    _validated_attachments,
    app,
)


class _AgentLoopBlock:
    def __init__(self, block_type, *, text="", block_id="", name="", tool_input=None):
        self.type = block_type
        self.text = text
        self.id = block_id
        self.name = name
        self.input = tool_input or {}

    def model_dump(self, **_kwargs):
        if self.type == "text":
            return {"type": "text", "text": self.text}
        return {
            "type": "tool_use",
            "id": self.id,
            "name": self.name,
            "input": self.input,
        }


def _agent_loop_response(*blocks):
    return SimpleNamespace(content=list(blocks), stop_reason="end_turn", usage=None)


def test_unverified_future_model_ids_are_not_offered():
    ids = {item["id"] for item in MODEL_OPTIONS}
    assert "global.anthropic.claude-sonnet-5" not in ids
    assert "global.anthropic.claude-fable-5-1" not in ids
    assert "global.anthropic.claude-opus-5" not in ids


def test_invalid_model_error_names_the_rejected_model():
    message = _friendly_agent_error(
        "Error code: 400 - {'message': 'The provided model identifier is invalid.'}",
        "invalid.model-id",
    )
    assert "invalid.model-id" in message
    assert "exact model/inference-profile ID" in message


def test_bedrock_credentials_require_access_and_secret_together():
    with pytest.raises(ValueError, match="both required"):
        BedrockCredentials.from_values(access_key="AKIATEST", region="us-east-1")


def test_bedrock_credentials_reject_default_chain():
    with pytest.raises(ValueError, match="both required"):
        BedrockCredentials.from_values(region="us-west-2")


def test_bedrock_client_receives_explicit_credentials_in_memory():
    credentials = BedrockCredentials.from_values(
        access_key="AKIATEST",
        secret_key="not-a-real-secret",
        region="ap-south-1",
    )
    with patch("AWS.backend.config.anthropic.AnthropicBedrock") as constructor:
        create_bedrock_client(credentials)
    constructor.assert_called_once()
    kwargs = constructor.call_args.kwargs
    assert kwargs["aws_region"] == "ap-south-1"
    assert kwargs["aws_access_key"] == "AKIATEST"
    assert kwargs["aws_secret_key"] == "not-a-real-secret"
    # No profile, session-token, or default-chain authentication is used.
    assert "aws_profile" not in kwargs
    assert "aws_session_token" not in kwargs
    # A long agent turn must outlive the SDK's default read timeout, and a
    # transient throttle should cost a retry instead of the whole turn.
    assert kwargs["timeout"].read >= 900.0
    assert kwargs["max_retries"] >= 4


def test_credentials_round_trip_through_windows_dpapi():
    store = SecureCredentialStore(Path("AWS/.data") / f"test-{uuid4().hex}.dpapi")
    original = BedrockCredentials.from_values(
        access_key="AKIATEST",
        secret_key="not-a-real-secret",
        region="ap-south-1",
    )
    try:
        store.save(original)
        assert b"not-a-real-secret" not in store.path.read_bytes()
        assert store.load() == original
    finally:
        store.clear()
    assert store.load() is None


def test_streaming_scp_deny_falls_back_to_invoke_model():
    response = httpx.Response(403, request=httpx.Request("POST", "https://bedrock.test"))
    denied = __import__("anthropic").PermissionDeniedError(
        "not authorized to perform bedrock:InvokeModelWithResponseStream",
        response=response,
        body={"Message": "explicit deny in a service control policy"},
    )
    client = MagicMock()
    client.messages.stream.side_effect = denied
    expected = object()
    client.messages.create.return_value = expected
    executor = MagicMock()
    agent = AgentCore(client=client, tool_executor=executor, mcp_tools=[])

    assert agent._create_message({"model": "test"}) is expected
    assert agent._create_message({"model": "test"}) is expected
    assert agent._create_message({"model": "other-model"}) is expected
    assert client.messages.stream.call_count == 2
    assert client.messages.create.call_count == 3
    assert executor.log.call_count == 2


def test_stream_fallback_does_not_mask_unrelated_access_denials():
    class ProviderError(Exception):
        def __init__(self, status_code, message):
            super().__init__(message)
            self.status_code = status_code

    unrelated = ProviderError(403, "AccessDenied: model entitlement is missing")
    unsupported = ProviderError(400, "This model does not support streaming")

    assert AgentCore._stream_access_denied(unrelated) is False
    assert AgentCore._stream_access_denied(unsupported) is True


def test_anthropic_stream_forwards_incremental_text_before_final_message():
    expected = SimpleNamespace(content=[], stop_reason="end_turn", usage=None)

    class FakeStream:
        text_stream = iter(["The answer ", "is streaming."])

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def get_final_message(self):
            return expected

    client = MagicMock()
    client.messages.stream.return_value = FakeStream()
    agent = AgentCore(client=client, tool_executor=MagicMock(), mcp_tools=[])
    agent.is_processing = True
    deltas = []

    response = agent._create_message(
        {"model": "anthropic.test"}, on_text_delta=deltas.append
    )

    assert response is expected
    assert "".join(deltas) == "The answer is streaming."


def test_stop_closes_active_model_stream_without_waiting_for_completion():
    stream_started = threading.Event()
    stream_closed = threading.Event()
    completed = threading.Event()
    final_messages = []
    errors = []

    class BlockingStream:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        @property
        def text_stream(self):
            def values():
                stream_started.set()
                yield "partial"
                stream_closed.wait(2)
            return values()

        def close(self):
            stream_closed.set()

        def get_final_message(self):
            raise AssertionError("A cancelled stream must not request a final message")

    client = MagicMock()
    client.messages.stream.return_value = BlockingStream()
    agent = AgentCore(client=client, tool_executor=MagicMock(), mcp_tools=[])
    agent.messages = [{"role": "user", "content": [{"type": "text", "text": "Go"}]}]

    agent.process_async(
        "anthropic.test",
        100,
        0.2,
        final_messages.append,
        MagicMock(),
        MagicMock(),
        errors.append,
        completed.set,
        on_stream_callback=lambda _text, _turn: None,
    )

    assert stream_started.wait(1)
    agent.stop_processing()
    assert completed.wait(1)
    assert stream_closed.is_set()
    assert final_messages == []
    assert errors == []


def test_stop_closes_active_stream_when_host_does_not_consume_deltas():
    stream_started = threading.Event()
    stream_closed = threading.Event()
    completed = threading.Event()
    errors = []

    class BlockingFinalStream:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def close(self):
            stream_closed.set()

        def get_final_message(self):
            stream_started.set()
            stream_closed.wait(2)
            return SimpleNamespace(content=[], stop_reason="end_turn", usage=None)

    client = MagicMock()
    client.messages.stream.return_value = BlockingFinalStream()
    agent = AgentCore(client=client, tool_executor=MagicMock(), mcp_tools=[])
    agent.messages = [{"role": "user", "content": [{"type": "text", "text": "Go"}]}]

    agent.process_async(
        "anthropic.test",
        100,
        0.2,
        MagicMock(),
        MagicMock(),
        MagicMock(),
        errors.append,
        completed.set,
    )

    assert stream_started.wait(1)
    agent.stop_processing()
    assert completed.wait(1)
    assert stream_closed.is_set()
    assert errors == []


def test_environment_scan_is_reused_for_unchanged_workspace_and_date():
    agent = AgentCore(client=MagicMock(), tool_executor=MagicMock(), mcp_tools=[])
    workspace = str(Path.cwd())

    with patch(
        "AWS.backend.agent_core.build_environment_block", return_value="\nENV"
    ) as build:
        agent.set_environment(workspace, today="2026-09-21")
        agent.set_environment(workspace, today="2026-09-21")
        agent.invalidate_environment_cache()
        agent.set_environment(workspace, today="2026-09-21")

    assert build.call_count == 2
    assert agent.system_prompt == SYSTEM_PROMPT

    agent.messages = [{
        "role": "user",
        "content": [{"type": "text", "text": "Inspect the workspace"}],
    }]
    agent._apply_message_cache()
    outbound = agent._messages_for_request()

    assert outbound is not agent.messages
    assert outbound[-1]["content"][-2]["cache_control"] == {"type": "ephemeral"}
    assert outbound[-1]["content"][-1]["text"] == "\nENV"
    assert "ENV" not in str(agent.messages)
    converse_content = BedrockConverseClient._messages(outbound)[-1]["content"]
    assert converse_content[-2] == {"cachePoint": {"type": "default"}}
    assert converse_content[-1] == {"text": "\nENV"}


def test_compaction_elides_only_old_successful_read_results():
    agent = AgentCore(client=MagicMock(), tool_executor=MagicMock(), mcp_tools=[])
    messages = [
        {
            "role": "assistant",
            "content": [{
                "type": "tool_use", "id": "read-error", "name": "read_file",
                "input": {"path": "missing.py"},
            }],
        },
        {
            "role": "user",
            "content": [{
                "type": "tool_result", "tool_use_id": "read-error",
                "content": "Error: file not found", "is_error": True,
            }],
        },
    ]
    for index in range(10):
        messages.extend([
            {
                "role": "assistant",
                "content": [{
                    "type": "tool_use", "id": f"read-{index}", "name": "read_file",
                    "input": {"path": f"{index}.py"},
                }],
            },
            {
                "role": "user",
                "content": [{
                    "type": "tool_result", "tool_use_id": f"read-{index}",
                    "content": f"READ_RESULT_{index}", "is_error": False,
                }],
            },
        ])
    messages.extend([
        {
            "role": "assistant",
            "content": [{
                "type": "tool_use", "id": "web-1", "name": "web_search",
                "input": {"query": "authoritative source"},
            }],
        },
        {
            "role": "user",
            "content": [{
                "type": "tool_result", "tool_use_id": "web-1",
                "content": "WEB_EVIDENCE https://example.com/source", "is_error": False,
            }],
        },
    ])
    messages.extend([
        {
            "role": "assistant",
            "content": [{
                "type": "tool_use", "id": "write-1", "name": "write_file",
                "input": {"path": "changed.py"},
            }],
        },
        {
            "role": "user",
            "content": [{
                "type": "tool_result", "tool_use_id": "write-1",
                "content": "WROTE_FILE", "is_error": False,
            }],
        },
    ])

    transcript = agent._messages_for_summary(messages)

    assert "READ_RESULT_0" not in transcript
    assert "READ_RESULT_1" not in transcript
    assert transcript.count("older read-only output omitted") == 2
    assert "READ_RESULT_2" in transcript
    assert "READ_RESULT_9" in transcript
    assert "Error: file not found" in transcript
    assert "WEB_EVIDENCE https://example.com/source" in transcript
    assert "WROTE_FILE" in transcript


def test_context_compaction_summarizes_old_turns_and_keeps_latest_turn():
    response = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="Goal: finish the API refactor. Tests pass.")],
        usage=SimpleNamespace(
            input_tokens=120,
            output_tokens=25,
            cache_read_input_tokens=80,
            cache_creation_input_tokens=15,
        ),
    )
    client = MagicMock()
    client.messages.stream.return_value.__enter__.return_value.get_final_message.return_value = response
    agent = AgentCore(client=client, tool_executor=MagicMock(), mcp_tools=[])
    agent.messages = [
        {"role": "user", "content": [{"type": "text", "text": "Refactor the API"}]},
        {"role": "assistant", "content": [{"type": "text", "text": "The refactor is complete."}]},
        {"role": "user", "content": [{"type": "text", "text": "Now update the UI"}]},
    ]

    result = agent.compact_history("anthropic.test", force=True)

    assert result["compacted"] is True
    compact_request = client.messages.stream.call_args.kwargs
    assert "temperature" not in compact_request
    assert result["inputTokens"] == 120
    assert result["cacheReadTokens"] == 80
    assert result["cacheWriteTokens"] == 15
    assert result["summary"] == "Goal: finish the API refactor. Tests pass."
    assert len(agent.messages) == 1
    content = agent.messages[0]["content"]
    assert "finish the API refactor" in content[0]["text"]
    assert content[1]["text"] == "Now update the UI"
    assert "Refactor the API" not in str(agent.messages)


def test_context_stats_are_exposed_without_a_provider_tokenizer():
    agent = AgentCore(client=MagicMock(), tool_executor=MagicMock(), mcp_tools=[])
    agent.messages = [{"role": "user", "content": [{"type": "text", "text": "x" * 400}]}]

    stats = agent.context_stats()

    assert stats["messages"] == 1
    assert stats["estimatedTokens"] >= 100
    assert stats["budgetTokens"] == 100_000
    assert stats["autoCompactPercent"] == 100
    assert AgentCore._AUTO_COMPACT_CHAR_BUDGET == AgentCore._HISTORY_CHAR_BUDGET


def test_image_base64_is_not_miscounted_as_language_context():
    agent = AgentCore(client=MagicMock(), tool_executor=MagicMock(), mcp_tools=[])
    agent.messages = [{
        "role": "user",
        "content": [{
            "type": "image",
            "source": {"type": "base64", "media_type": "image/png", "data": "a" * 1_000_000},
        }],
    }]

    stats = agent.context_stats()

    assert stats["estimatedTokens"] == 2_000
    assert stats["percent"] < 100


def test_automatic_compaction_never_discards_the_only_unanswered_turn():
    agent = AgentCore(client=MagicMock(), tool_executor=MagicMock(), mcp_tools=[])
    agent.messages = [{
        "role": "user",
        "content": [{"type": "text", "text": "new request"}],
    }]

    source, recent = agent._split_for_compaction(force=False)

    assert source == []
    assert recent == agent.messages


def test_automatic_compaction_can_shrink_an_oversized_active_tool_turn():
    agent = AgentCore(client=MagicMock(), tool_executor=MagicMock(), mcp_tools=[])
    agent._COMPACT_KEEP_CHAR_BUDGET = 300
    opening = {"role": "user", "content": [{"type": "text", "text": "Research it"}]}
    agent.messages = [opening]
    for index in range(4):
        agent.messages.extend([
            {
                "role": "assistant",
                "content": [{
                    "type": "tool_use", "id": f"tool-{index}", "name": "read_file",
                    "input": {"path": f"{index}.py"},
                }],
            },
            {
                "role": "user",
                "content": [{
                    "type": "tool_result", "tool_use_id": f"tool-{index}",
                    "content": "x" * 180,
                }],
            },
        ])

    source, recent = agent._split_for_compaction(force=False)

    assert source[0] is opening
    assert recent[0] is opening
    assert len(source) > 1
    assert len(recent) > 1
    for collection in (source[1:], recent[1:]):
        for position, message in enumerate(collection):
            if message["role"] == "assistant":
                assert collection[position + 1]["role"] == "user"
                assert collection[position + 1]["content"][0]["type"] == "tool_result"


def test_repeated_active_turn_compaction_replaces_summary_and_trim_keeps_request():
    responses = [
        SimpleNamespace(
            content=[SimpleNamespace(type="text", text=f"summary {index}")],
            usage=SimpleNamespace(input_tokens=10, output_tokens=2),
        )
        for index in (1, 2)
    ]
    agent = AgentCore(client=MagicMock(), tool_executor=MagicMock(), mcp_tools=[])
    agent._AUTO_COMPACT_CHAR_BUDGET = 1
    agent._COMPACT_KEEP_CHAR_BUDGET = 300
    original_request = "Preserve this exact active request " + ("q" * 80)
    agent.messages = [{
        "role": "user", "content": [{"type": "text", "text": original_request}],
    }]

    def append_exchange(index):
        agent.messages.extend([
            {
                "role": "assistant",
                "content": [{
                    "type": "tool_use", "id": f"tool-{index}", "name": "read_file",
                    "input": {"path": f"{index}.py"},
                }],
            },
            {
                "role": "user",
                "content": [{
                    "type": "tool_result", "tool_use_id": f"tool-{index}",
                    "content": str(index) * 180,
                }],
            },
        ])

    for index in range(4):
        append_exchange(index)

    with patch.object(agent, "_create_message", side_effect=responses):
        assert agent.compact_history("anthropic.test", force=False)["compacted"] is True
        for index in range(4, 7):
            append_exchange(index)
        assert agent.compact_history("anthropic.test", force=False)["compacted"] is True

    assert str(agent.messages).count(agent._COMPACTION_SUMMARY_PREFIX) == 1
    assert original_request in str(agent.messages)
    before_trim = json.dumps(agent.messages)
    agent._HISTORY_CHAR_BUDGET = 100
    agent._trim_history()
    assert json.dumps(agent.messages) == before_trim


def test_temperature_deprecation_retries_without_sampling_for_any_provider():
    response = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="Done")],
        stop_reason="end_turn",
        usage=SimpleNamespace(input_tokens=4, output_tokens=1),
    )
    agent = AgentCore(client=MagicMock(), tool_executor=MagicMock(), mcp_tools=[])
    agent.messages = [{"role": "user", "content": [{"type": "text", "text": "Fix it"}]}]
    agent.is_processing = True
    requests = []

    def create_message(request):
        requests.append(dict(request))
        if len(requests) == 1:
            raise RuntimeError("`temperature` is deprecated for this model.")
        return response

    with patch.object(agent, "_create_message", side_effect=create_message) as create:
        agent._process_loop(
            "future-provider.model", 1000, 0.2,
            MagicMock(), MagicMock(), MagicMock(), MagicMock(),
        )

    assert create.call_count == 2
    assert requests[0]["temperature"] == 0.2
    assert "temperature" not in requests[1]


def test_agent_reports_prompt_cache_usage_with_normal_token_usage():
    response = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="Done")],
        stop_reason="end_turn",
        usage=SimpleNamespace(
            input_tokens=40,
            output_tokens=5,
            cache_read_input_tokens=30,
            cache_creation_input_tokens=10,
        ),
    )
    agent = AgentCore(client=MagicMock(), tool_executor=MagicMock(), mcp_tools=[])
    agent.messages = [{"role": "user", "content": [{"type": "text", "text": "Go"}]}]
    agent.is_processing = True
    usage_events = []

    with patch.object(agent, "_create_message", return_value=response):
        agent._process_loop(
            "anthropic.test", 100, 0.2,
            MagicMock(), MagicMock(), MagicMock(), lambda error: pytest.fail(error),
            on_usage_callback=lambda *values: usage_events.append(values),
        )

    assert usage_events == [(40, 5, 30, 10)]


def test_office_tool_schemas_are_loaded_only_for_relevant_context():
    tools = [
        {"name": "read_file"},
        {"name": "read_vba"},
        {"name": "import_vba_module"},
        {"name": "run_excel_macro"},
    ]
    agent = AgentCore(client=MagicMock(), tool_executor=MagicMock(), mcp_tools=tools)
    agent.messages = [{
        "role": "user",
        "content": [{"type": "text", "text": "Fix this Python module"}],
    }]

    assert [tool["name"] for tool in agent._active_tools()] == ["read_file"]

    agent.add_user_message("Now update the Excel workbook macro")
    assert [tool["name"] for tool in agent._active_tools()] == [
        "read_file", "read_vba", "import_vba_module", "run_excel_macro",
    ]

    agent.mode = "ask"
    assert [tool["name"] for tool in agent._active_tools()] == [
        "read_file", "read_vba",
    ]


def test_office_workspace_file_enables_vba_tools_without_prompt_keywords():
    tools = [{"name": "read_file"}, {"name": "read_vba"}]
    agent = AgentCore(client=MagicMock(), tool_executor=MagicMock(), mcp_tools=tools)
    agent._env_block = "\nWorkspace layout:\n  financial-model.xlsm"
    agent.messages = [{
        "role": "user",
        "content": [{"type": "text", "text": "Please inspect this project"}],
    }]

    assert [tool["name"] for tool in agent._active_tools()] == [
        "read_file", "read_vba",
    ]


def test_discovered_office_file_enables_vba_tools_during_the_same_turn():
    tools = [{"name": "search_files"}, {"name": "read_vba"}]
    agent = AgentCore(client=MagicMock(), tool_executor=MagicMock(), mcp_tools=tools)
    agent.messages = [
        {
            "role": "user",
            "content": [{"type": "text", "text": "Find the relevant business file"}],
        },
        {
            "role": "assistant",
            "content": [{
                "type": "tool_use", "id": "search-1", "name": "search_files",
                "input": {"directory": ".", "pattern": "*"},
            }],
        },
        {
            "role": "user",
            "content": [{
                "type": "tool_result", "tool_use_id": "search-1",
                "content": "nested/finance.xlsm",
            }],
        },
    ]

    assert [tool["name"] for tool in agent._active_tools()] == [
        "search_files", "read_vba",
    ]


def test_long_tool_turn_does_not_forget_original_office_request():
    tools = [{"name": "read_file"}, {"name": "read_vba"}]
    agent = AgentCore(client=MagicMock(), tool_executor=MagicMock(), mcp_tools=tools)
    agent.messages = [{
        "role": "user",
        "content": [{"type": "text", "text": "Analyze this Excel issue"}],
    }]
    for index in range(6):
        agent.messages.extend([
            {
                "role": "assistant",
                "content": [{
                    "type": "tool_use", "id": f"read-{index}", "name": "read_file",
                    "input": {"path": f"generic-{index}.txt"},
                }],
            },
            {
                "role": "user",
                "content": [{
                    "type": "tool_result", "tool_use_id": f"read-{index}",
                    "content": "generic text",
                }],
            },
        ])

    assert [tool["name"] for tool in agent._active_tools()] == [
        "read_file", "read_vba",
    ]


def test_update_plan_tool_is_bounded_and_requires_one_active_step():
    executor = MCPToolExecutor(log_callback=lambda _message: None)
    schema = next(tool for tool in MCP_TOOLS if tool["name"] == "update_plan")

    result = json.loads(executor.execute("update_plan", {
        "explanation": "Start with evidence",
        "steps": [
            {"step": "Inspect the failure", "status": "completed"},
            {"step": "Implement the fix", "status": "in_progress"},
            {"step": "Run focused tests", "status": "pending"},
        ],
    }))

    assert schema["input_schema"]["properties"]["steps"]["maxItems"] == 12
    assert result["ok"] is True
    assert result["completed"] == 1
    assert result["total"] == 3
    invalid = executor.execute("update_plan", {
        "steps": [
            {"step": "One", "status": "pending"},
            {"step": "Two", "status": "pending"},
        ],
    })
    assert invalid.startswith("Error:")
    executor.read_only = True
    assert json.loads(executor.execute("update_plan", {
        "steps": [
            {"step": "Review", "status": "in_progress"},
            {"step": "Report", "status": "pending"},
        ],
    }))["ok"] is True


def test_unsupported_tools_are_not_retried_on_later_model_turns():
    response = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="Done")],
        stop_reason="end_turn",
        usage=None,
    )
    executor = MagicMock()
    agent = AgentCore(
        client=MagicMock(),
        tool_executor=executor,
        mcp_tools=[{"name": "read_file", "description": "", "input_schema": {}}],
    )
    agent.messages = [{"role": "user", "content": [{"type": "text", "text": "One"}]}]
    agent.is_processing = True
    requests = []

    def create_message(request):
        requests.append(dict(request))
        if "tools" in request:
            raise RuntimeError("api_not_supported")
        return response

    with patch.object(agent, "_create_message", side_effect=create_message):
        agent._process_loop(
            "provider.model", 100, 0.2,
            MagicMock(), MagicMock(), MagicMock(), MagicMock(),
        )
        agent.add_user_message("Two")
        agent._process_loop(
            "provider.model", 100, 0.2,
            MagicMock(), MagicMock(), MagicMock(), MagicMock(),
        )

    assert "tools" in requests[0]
    assert all("tools" not in request for request in requests[1:])
    assert executor.log.call_count == 1


def test_model_turn_budget_reserves_one_tools_disabled_final_answer():
    responses = [
        _agent_loop_response(_AgentLoopBlock(
            "tool_use", block_id="tool-1", name="read_file",
            tool_input={"path": "one.py"},
        )),
        _agent_loop_response(_AgentLoopBlock(
            "tool_use", block_id="tool-2", name="read_file",
            tool_input={"path": "two.py"},
        )),
        _agent_loop_response(_AgentLoopBlock("text", text="Completed work; tests pending.")),
    ]
    requests = []
    executor = MagicMock()
    executor.execute.side_effect = ["one", "two"]
    agent = AgentCore(
        client=MagicMock(),
        tool_executor=executor,
        mcp_tools=[{"name": "read_file", "description": "", "input_schema": {}}],
    )
    agent._MAX_MODEL_TURNS = 2
    agent._MODEL_TURN_WARNING_MARGIN = 1
    agent.messages = [{"role": "user", "content": [{"type": "text", "text": "Work"}]}]
    agent.is_processing = True
    final = []
    errors = []
    statuses = []
    deltas = []

    def create_message(request, on_text_delta=None):
        requests.append(dict(request))
        if len(requests) == 3 and on_text_delta is not None:
            on_text_delta("Completed")
        return responses.pop(0)

    with patch.object(agent, "_create_message", side_effect=create_message):
        agent._process_loop(
            "anthropic.test", 100, 0.2,
            final.append, MagicMock(), MagicMock(), errors.append,
            on_stream_callback=lambda text, turn: deltas.append((text, turn)),
            on_model_status_callback=lambda phase, turn: statuses.append((phase, turn)),
        )

    assert len(requests) == 3
    assert "tools" in requests[0] and "tools" in requests[1]
    assert "tools" not in requests[2]
    assert "Tool-budget finalization" in requests[2]["system"][0]["text"]
    assert executor.execute.call_count == 2
    assert final == ["Completed work; tests pending."]
    assert errors == []
    assert deltas[-1] == ("Completed", 3)
    assert statuses[-1] == ("finalizing", 3)


def test_repeated_tool_observations_trigger_early_final_answer():
    inputs = [
        {"path": "same.py", "line": 1},
        {"line": 1, "path": "same.py"},
        {"path": "same.py", "line": 1},
    ]
    responses = [
        _agent_loop_response(_AgentLoopBlock(
            "tool_use", block_id=f"tool-{index}", name="read_file", tool_input=value,
        ))
        for index, value in enumerate(inputs, 1)
    ]
    responses.append(_agent_loop_response(
        _AgentLoopBlock("text", text="I stopped the repeated inspection."),
    ))
    requests = []
    executor = MagicMock()
    executor.execute.return_value = "unchanged contents"
    agent = AgentCore(
        client=MagicMock(),
        tool_executor=executor,
        mcp_tools=[{"name": "read_file", "description": "", "input_schema": {}}],
    )
    agent.messages = [{"role": "user", "content": [{"type": "text", "text": "Inspect"}]}]
    agent.is_processing = True
    final = []
    errors = []

    def create_message(request):
        requests.append(dict(request))
        return responses.pop(0)

    with patch.object(agent, "_create_message", side_effect=create_message):
        agent._process_loop(
            "anthropic.test", 100, 0.2,
            final.append, MagicMock(), MagicMock(), errors.append,
        )

    assert len(requests) == 4
    assert all("tools" in request for request in requests[:3])
    assert "tools" not in requests[3]
    assert "repeated observations" in requests[3]["system"][0]["text"]
    assert executor.execute.call_count == 3
    assert final == ["I stopped the repeated inspection."]
    assert errors == []


def test_alternating_tool_cycle_triggers_final_answer():
    calls = [
        ("tool-1", "a.py"),
        ("tool-2", "b.py"),
        ("tool-3", "a.py"),
        ("tool-4", "b.py"),
    ]
    responses = [
        _agent_loop_response(_AgentLoopBlock(
            "tool_use", block_id=block_id, name="read_file",
            tool_input={"path": path},
        ))
        for block_id, path in calls
    ]
    responses.append(_agent_loop_response(
        _AgentLoopBlock("text", text="Stopped after detecting an A/B cycle."),
    ))
    requests = []
    executor = MagicMock()
    executor.execute.side_effect = ["A", "B", "A", "B"]
    agent = AgentCore(
        client=MagicMock(),
        tool_executor=executor,
        mcp_tools=[{"name": "read_file", "description": "", "input_schema": {}}],
    )
    agent.messages = [{"role": "user", "content": [{"type": "text", "text": "Inspect"}]}]
    agent.is_processing = True
    final = []

    def create_message(request):
        requests.append(dict(request))
        return responses.pop(0)

    with patch.object(agent, "_create_message", side_effect=create_message):
        agent._process_loop(
            "anthropic.test", 100, 0.2,
            final.append, MagicMock(), MagicMock(), lambda error: pytest.fail(error),
        )

    assert len(requests) == 5
    assert "tools" not in requests[-1]
    assert executor.execute.call_count == 4
    assert final == ["Stopped after detecting an A/B cycle."]


def test_changed_tool_results_are_progress_not_a_loop():
    responses = [
        _agent_loop_response(_AgentLoopBlock(
            "tool_use", block_id=f"tool-{index}", name="run_terminal_command",
            tool_input={"command": "check"},
        ))
        for index in range(1, 4)
    ]
    responses.append(_agent_loop_response(_AgentLoopBlock("text", text="Checks passed.")))
    requests = []
    executor = MagicMock()
    executor.execute.side_effect = ["state 1", "state 2", "state 3"]
    agent = AgentCore(
        client=MagicMock(),
        tool_executor=executor,
        mcp_tools=[{
            "name": "run_terminal_command", "description": "", "input_schema": {},
        }],
    )
    agent.messages = [{"role": "user", "content": [{"type": "text", "text": "Check"}]}]
    agent.is_processing = True
    final = []

    def create_message(request):
        requests.append(dict(request))
        return responses.pop(0)

    with patch.object(agent, "_create_message", side_effect=create_message):
        agent._process_loop(
            "anthropic.test", 100, 0.2,
            final.append, MagicMock(), MagicMock(), lambda error: pytest.fail(error),
        )

    assert len(requests) == 4
    assert all("tools" in request for request in requests)
    assert executor.execute.call_count == 3
    assert final == ["Checks passed."]


def test_independent_read_tools_run_in_parallel_but_results_keep_model_order():
    class ParallelReadExecutor:
        def __init__(self):
            self.barrier = threading.Barrier(2)
            self.second_finished = threading.Event()
            self.completed = []
            self.lock = threading.Lock()

        def execute(self, _name, tool_input):
            value = tool_input["path"]
            self.barrier.wait(timeout=2)
            if value == "first.py":
                assert self.second_finished.wait(2)
            else:
                with self.lock:
                    self.completed.append(value)
                self.second_finished.set()
                return f"contents:{value}"
            with self.lock:
                self.completed.append(value)
            return f"contents:{value}"

        def log(self, _message):
            pass

    responses = [
        _agent_loop_response(
            _AgentLoopBlock(
                "tool_use", block_id="tool-1", name="read_file",
                tool_input={"path": "first.py"},
            ),
            _AgentLoopBlock(
                "tool_use", block_id="tool-2", name="read_file",
                tool_input={"path": "second.py"},
            ),
        ),
        _agent_loop_response(_AgentLoopBlock("text", text="Both files inspected.")),
    ]
    executor = ParallelReadExecutor()
    agent = AgentCore(
        client=MagicMock(),
        tool_executor=executor,
        mcp_tools=[{"name": "read_file", "description": "", "input_schema": {}}],
    )
    agent.messages = [{"role": "user", "content": [{"type": "text", "text": "Read"}]}]
    agent.is_processing = True
    calls = []
    results = []

    with patch.object(agent, "_create_message", side_effect=responses):
        agent._process_loop(
            "anthropic.test", 100, 0.2,
            MagicMock(),
            lambda name, value: calls.append((name, value["path"])),
            lambda name, value, result, _elapsed: results.append(
                (name, value["path"], result)
            ),
            lambda error: pytest.fail(error),
        )

    assert executor.completed == ["second.py", "first.py"]
    assert calls == [("read_file", "first.py"), ("read_file", "second.py")]
    assert [item[1] for item in results] == ["first.py", "second.py"]
    tool_result_message = next(
        message for message in agent.messages
        if message["role"] == "user"
        and message["content"][0].get("type") == "tool_result"
    )
    assert [block["tool_use_id"] for block in tool_result_message["content"]] == [
        "tool-1", "tool-2",
    ]


def test_stopping_a_parallel_read_batch_keeps_every_tool_result_paired():
    class CancellableReadExecutor:
        def __init__(self):
            self.started = 0
            self.started_lock = threading.Lock()
            self.all_started = threading.Event()
            self.cancelled = threading.Event()

        def execute(self, _name, _tool_input):
            with self.started_lock:
                self.started += 1
                if self.started == 2:
                    self.all_started.set()
            assert self.cancelled.wait(2)
            return "Tool execution was cancelled by the user."

        def cancel_current_process(self):
            self.cancelled.set()

        def log(self, _message):
            pass

    response = _agent_loop_response(
        _AgentLoopBlock(
            "tool_use", block_id="tool-1", name="read_file",
            tool_input={"path": "first.py"},
        ),
        _AgentLoopBlock(
            "tool_use", block_id="tool-2", name="read_file",
            tool_input={"path": "second.py"},
        ),
    )
    executor = CancellableReadExecutor()
    agent = AgentCore(client=MagicMock(), tool_executor=executor, mcp_tools=[])
    agent.messages = [{"role": "user", "content": [{"type": "text", "text": "Read"}]}]
    agent.is_processing = True

    with patch.object(agent, "_create_message", return_value=response):
        worker = threading.Thread(
            target=agent._process_loop,
            args=(
                "anthropic.test", 100, 0.2,
                MagicMock(), MagicMock(), MagicMock(), MagicMock(),
            ),
        )
        worker.start()
        assert executor.all_started.wait(2)
        agent.stop_processing()
        worker.join(2)

    assert not worker.is_alive()
    paired = agent.messages[-1]["content"]
    assert [block["tool_use_id"] for block in paired] == ["tool-1", "tool-2"]
    assert all(block["is_error"] for block in paired)


def test_mixed_read_and_mutating_tool_batch_stays_serial():
    class RecordingExecutor:
        def __init__(self):
            self.thread_ids = []

        def execute(self, name, _tool_input):
            self.thread_ids.append((name, threading.get_ident()))
            return f"completed:{name}"

        def log(self, _message):
            pass

    responses = [
        _agent_loop_response(
            _AgentLoopBlock(
                "tool_use", block_id="tool-1", name="read_file",
                tool_input={"path": "one.py"},
            ),
            _AgentLoopBlock(
                "tool_use", block_id="tool-2", name="write_file",
                tool_input={"path": "two.py", "content": "changed"},
            ),
        ),
        _agent_loop_response(_AgentLoopBlock("text", text="Done.")),
    ]
    executor = RecordingExecutor()
    agent = AgentCore(
        client=MagicMock(), tool_executor=executor,
        mcp_tools=[
            {"name": "read_file", "description": "", "input_schema": {}},
            {"name": "write_file", "description": "", "input_schema": {}},
        ],
    )
    agent.messages = [{"role": "user", "content": [{"type": "text", "text": "Work"}]}]
    agent.is_processing = True
    loop_thread = threading.get_ident()

    with patch.object(agent, "_create_message", side_effect=responses):
        agent._process_loop(
            "anthropic.test", 100, 0.2,
            MagicMock(), MagicMock(), MagicMock(), lambda error: pytest.fail(error),
        )

    assert executor.thread_ids == [
        ("read_file", loop_thread),
        ("write_file", loop_thread),
    ]


def test_empty_budget_finalization_gets_a_deterministic_fallback():
    response = _agent_loop_response()
    agent = AgentCore(client=MagicMock(), tool_executor=MagicMock(), mcp_tools=[])
    agent._MAX_MODEL_TURNS = 0
    agent.messages = [{"role": "user", "content": [{"type": "text", "text": "Work"}]}]
    agent.is_processing = True
    final = []
    errors = []

    with patch.object(agent, "_create_message", return_value=response) as create:
        agent._process_loop(
            "anthropic.test", 100, 0.2,
            final.append, MagicMock(), MagicMock(), errors.append,
        )

    assert create.call_count == 1
    assert "tools" not in create.call_args.args[0]
    assert len(final) == 1
    assert "tool budget" in final[0]
    assert errors == []
    assert agent.messages[-1]["content"][-1]["text"] == final[0]


def test_agent_automatically_compacts_before_crossing_context_guard():
    class TextBlock:
        type = "text"

        def __init__(self, text):
            self.text = text

        def model_dump(self, **_kwargs):
            return {"type": "text", "text": self.text}

    def stream_for(text, input_tokens, output_tokens):
        stream = MagicMock()
        stream.__enter__.return_value.get_final_message.return_value = SimpleNamespace(
            content=[TextBlock(text)],
            usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens),
            stop_reason="end_turn",
        )
        return stream

    client = MagicMock()
    client.messages.stream.side_effect = [
        stream_for("Durable compacted state", 50, 10),
        stream_for("Final answer", 20, 5),
    ]
    agent = AgentCore(client=client, tool_executor=MagicMock(), mcp_tools=[])
    agent._AUTO_COMPACT_CHAR_BUDGET = 1
    agent._COMPACT_KEEP_CHAR_BUDGET = 1
    agent.messages = [
        {"role": "user", "content": [{"type": "text", "text": "Old context"}]},
        {"role": "assistant", "content": [{"type": "text", "text": "Old response"}]},
        {"role": "user", "content": [{"type": "text", "text": "Continue"}]},
    ]
    compactions = []
    agent.is_processing = True

    agent._process_loop(
        "anthropic.test",
        100,
        0.2,
        lambda _text: None,
        lambda _name, _input: None,
        lambda _name, _input, _result, _elapsed: None,
        lambda error: pytest.fail(error),
        on_compaction_callback=compactions.append,
    )

    assert len(compactions) == 1
    assert compactions[0]["summary"] == "Durable compacted state"
    assert client.messages.stream.call_count == 2


def test_tool_preamble_is_reported_as_work_and_tool_free_text_as_final():
    class Block:
        def __init__(self, block_type, *, text="", block_id="", name="", tool_input=None):
            self.type = block_type
            self.text = text
            self.id = block_id
            self.name = name
            self.input = tool_input or {}

        def model_dump(self, **_kwargs):
            if self.type == "text":
                return {"type": "text", "text": self.text}
            return {"type": "tool_use", "id": self.id, "name": self.name, "input": self.input}

    def stream_for(content, stop_reason):
        stream = MagicMock()
        stream.__enter__.return_value.get_final_message.return_value = SimpleNamespace(
            content=content,
            usage=SimpleNamespace(input_tokens=10, output_tokens=5),
            stop_reason=stop_reason,
        )
        return stream

    client = MagicMock()
    client.messages.stream.side_effect = [
        stream_for(
            [
                Block("text", text="I will inspect the file."),
                Block("tool_use", block_id="tool-1", name="read_file", tool_input={"path": "main.py"}),
            ],
            "tool_use",
        ),
        stream_for([Block("text", text="The implementation is complete.")], "end_turn"),
    ]
    executor = MagicMock()
    executor.execute.return_value = "file contents"
    agent = AgentCore(client=client, tool_executor=executor, mcp_tools=[])
    agent.messages = [{"role": "user", "content": [{"type": "text", "text": "Inspect it"}]}]
    agent.is_processing = True
    final_messages = []
    work_messages = []

    agent._process_loop(
        "anthropic.test",
        100,
        0.2,
        final_messages.append,
        lambda _name, _input: None,
        lambda _name, _input, _result, _elapsed: None,
        lambda error: pytest.fail(error),
        on_intermediate_text_callback=work_messages.append,
    )

    assert work_messages == ["I will inspect the file."]
    assert final_messages == ["The implementation is complete."]


def test_response_only_parsed_output_is_removed_before_history_replay():
    agent = AgentCore(client=MagicMock(), tool_executor=MagicMock(), mcp_tools=[])
    history = [
        {"role": "user", "content": [{"type": "text", "text": "Build the UI"}]},
        {
            "role": "assistant",
            "content": [
                {
                    "type": "text",
                    "text": "I will inspect the project.",
                    "parsed_output": {"response": "provider-only metadata"},
                    "citations": None,
                }
            ],
        },
    ]

    sanitized = agent._sanitize_messages(history)

    assert sanitized[1]["content"] == [
        {"type": "text", "text": "I will inspect the project."}
    ]
    assert "parsed_output" not in str(sanitized)


def test_history_sanitizer_supports_lightweight_converse_blocks():
    class ConverseStyleBlock:
        def model_dump(self):
            return {"type": "text", "text": "Bedrock Converse response"}

    clean = AgentCore._sanitize_content_block(ConverseStyleBlock())

    assert clean == {"type": "text", "text": "Bedrock Converse response"}


@pytest.mark.parametrize(
    "result",
    [
        "Error: file not found",
        "STDERR:\nfailed\nEXIT CODE: 1",
        'Successfully wrote file\nPython syntax check: FAILED - SyntaxError',
        '{"ok": false, "errors": [{"message": "invalid syntax"}]}',
    ],
)
def test_tool_failures_are_explicitly_classified_for_the_model(result):
    assert AgentCore._tool_result_failed(result) is True


def test_bedrock_converse_preserves_tool_error_status():
    converted = BedrockConverseClient._content_block(
        {
            "type": "tool_result",
            "tool_use_id": "tool-1",
            "content": "Syntax check failed",
            "is_error": True,
        }
    )

    assert converted["toolResult"]["status"] == "error"


def test_loading_an_affected_saved_session_repairs_parsed_output():
    session_file = Path("AWS/.data/sessions") / f"test-{uuid4().hex}.json"
    try:
        session_file.parent.mkdir(parents=True, exist_ok=True)
        session_file.write_text(
            json.dumps(
                [
                    {"role": "user", "content": [{"type": "text", "text": "Continue"}]},
                    {
                        "role": "assistant",
                        "content": [
                            {"type": "text", "text": "Working", "parsed_output": {"bad": True}}
                        ],
                    },
                ]
            ),
            encoding="utf-8",
        )
        agent = AgentCore(client=MagicMock(), tool_executor=MagicMock(), mcp_tools=[])

        agent.set_session_file(str(session_file))

        assert agent.messages[1]["content"] == [{"type": "text", "text": "Working"}]
    finally:
        session_file.unlink(missing_ok=True)


def test_agent_never_sends_parsed_output_back_to_bedrock():
    class TextBlock:
        type = "text"
        text = "Done"

        def model_dump(self, **_kwargs):
            return {"type": "text", "text": self.text, "parsed_output": {"internal": True}}

    response = SimpleNamespace(
        content=[TextBlock()],
        usage=SimpleNamespace(input_tokens=10, output_tokens=2),
        stop_reason="end_turn",
    )
    client = MagicMock()
    client.messages.stream.return_value.__enter__.return_value.get_final_message.return_value = response
    agent = AgentCore(client=client, tool_executor=MagicMock(), mcp_tools=[])
    agent.messages = [
        {"role": "user", "content": [{"type": "text", "text": "Continue"}]},
        {
            "role": "assistant",
            "content": [{"type": "text", "text": "Old", "parsed_output": {"bad": True}}],
        },
        {"role": "user", "content": [{"type": "text", "text": "Next"}]},
    ]
    agent.is_processing = True

    agent._process_loop(
        "anthropic.test",
        100,
        0.2,
        lambda _text: None,
        lambda _name, _input: None,
        lambda _name, _input, _result, _elapsed: None,
        lambda error: pytest.fail(error),
    )

    sent_messages = client.messages.stream.call_args.kwargs["messages"]
    assert "parsed_output" not in str(sent_messages)
    assert "parsed_output" not in str(agent.messages)


def test_converse_client_resolves_profile_and_translates_tools():
    credentials = BedrockCredentials.from_values(
        access_key="AKIATEST",
        secret_key="not-a-real-secret",
        region="us-east-1",
    )
    runtime = MagicMock()
    runtime.converse.return_value = {
        "output": {
            "message": {
                "content": [
                    {"text": "I will inspect it."},
                    {
                        "toolUse": {
                            "toolUseId": "tool-1",
                            "name": "read_file",
                            "input": {"path": "README.md"},
                        }
                    },
                ]
            }
        },
        "stopReason": "tool_use",
        "usage": {
            "inputTokens": 10,
            "outputTokens": 5,
            "cacheReadInputTokens": 7,
            "cacheWriteInputTokens": 3,
        },
    }
    with (
        patch("AWS.backend.bedrock_converse.boto3.client", return_value=runtime),
        patch(
            "AWS.backend.bedrock_converse.resolve_inference_profile",
            return_value="us.openai.gpt-6-astra-profile",
        ),
    ):
        client = BedrockConverseClient(credentials)
        response = client.messages.create(
            model="openai.gpt-6-astra",
            max_tokens=1000,
            temperature=0.2,
            system=[{"type": "text", "text": "You are a coding agent."}],
            messages=[{"role": "user", "content": [{"type": "text", "text": "Read it"}]}],
            tools=[
                {
                    "name": "read_file",
                    "description": "Read a file",
                    "input_schema": {"type": "object", "properties": {}},
                }
            ],
        )

    call = runtime.converse.call_args.kwargs
    assert call["modelId"] == "us.openai.gpt-6-astra-profile"
    assert call["messages"] == [{"role": "user", "content": [{"text": "Read it"}]}]
    assert call["toolConfig"]["tools"][0]["toolSpec"]["name"] == "read_file"
    assert response.content[0].text == "I will inspect it."
    assert response.content[1].type == "tool_use"
    assert response.usage.input_tokens == 10
    assert response.usage.cache_read_input_tokens == 7
    assert response.usage.cache_creation_input_tokens == 3


def test_converse_stream_forwards_text_and_assembles_tool_input():
    credentials = BedrockCredentials.from_values(
        access_key="AKIATEST",
        secret_key="not-a-real-secret",
        region="us-east-1",
    )
    runtime = MagicMock()
    runtime.converse_stream.return_value = {
        "stream": iter(
            [
                {"messageStart": {"role": "assistant"}},
                {
                    "contentBlockStart": {
                        "contentBlockIndex": 99,
                        "start": {"reasoningContent": {}},
                    }
                },
                {
                    "contentBlockDelta": {
                        "contentBlockIndex": 99,
                        "delta": {"reasoningContent": {"text": "private reasoning"}},
                    }
                },
                {"contentBlockStop": {"contentBlockIndex": 99}},
                {"contentBlockStart": {"contentBlockIndex": 0, "start": {}}},
                {
                    "contentBlockDelta": {
                        "contentBlockIndex": 0,
                        "delta": {"text": "Inspecting "},
                    }
                },
                {
                    "contentBlockDelta": {
                        "contentBlockIndex": 0,
                        "delta": {"text": "now."},
                    }
                },
                {"contentBlockStop": {"contentBlockIndex": 0}},
                {
                    "contentBlockStart": {
                        "contentBlockIndex": 1,
                        "start": {
                            "toolUse": {
                                "toolUseId": "tool-1",
                                "name": "read_file",
                            }
                        },
                    }
                },
                {
                    "contentBlockDelta": {
                        "contentBlockIndex": 1,
                        "delta": {"toolUse": {"input": '{"path":"READ'}},
                    }
                },
                {
                    "contentBlockDelta": {
                        "contentBlockIndex": 1,
                        "delta": {"toolUse": {"input": 'ME.md"}'}},
                    }
                },
                {"contentBlockStop": {"contentBlockIndex": 1}},
                {"messageStop": {"stopReason": "tool_use"}},
                {
                    "metadata": {
                        "usage": {
                            "inputTokens": 12,
                            "outputTokens": 7,
                            "cacheReadInputTokens": 9,
                            "cacheWriteInputTokens": 4,
                        }
                    }
                },
            ]
        )
    }
    with (
        patch("AWS.backend.bedrock_converse.boto3.client", return_value=runtime),
        patch(
            "AWS.backend.bedrock_converse.resolve_inference_profile",
            return_value="us.openai.test-profile",
        ),
    ):
        client = BedrockConverseClient(credentials)
        with client.messages.stream(
            model="openai.test", max_tokens=100, messages=[]
        ) as stream:
            deltas = list(stream.text_stream)
            response = stream.get_final_message()

    assert deltas == ["Inspecting ", "now."]
    assert response.content[0].text == "Inspecting now."
    assert response.content[1].name == "read_file"
    assert response.content[1].input == {"path": "README.md"}
    assert len(response.content) == 2
    assert response.stop_reason == "tool_use"
    assert response.usage.output_tokens == 7
    assert response.usage.cache_read_input_tokens == 9
    assert response.usage.cache_creation_input_tokens == 4
    runtime.converse_stream.assert_called_once()


def test_converse_reuses_discovered_profile_without_another_aws_catalog_call():
    credentials = BedrockCredentials.from_values(
        access_key="AKIATEST",
        secret_key="not-a-real-secret",
        region="us-east-1",
    )
    options = [
        {"id": "openai.test-model"},
        {
            "id": "global.openai.test-profile",
            "sourceModelIds": ["openai.test-model"],
        }
    ]
    with (
        patch("AWS.backend.bedrock_converse.boto3.client"),
        patch(
            "AWS.backend.bedrock_converse.resolve_inference_profile"
        ) as network_resolution,
    ):
        client = BedrockConverseClient(
            credentials, model_options=[{"id": "openai.test-model"}]
        )
        assert client._resolve_model("openai.test-model") == "openai.test-model"
        client.set_model_options(options)
        resolved = client._resolve_model("openai.test-model")

    assert resolved == "global.openai.test-profile"
    network_resolution.assert_not_called()


def test_converse_stream_surfaces_provider_error_events():
    credentials = BedrockCredentials.from_values(
        access_key="AKIATEST",
        secret_key="not-a-real-secret",
        region="us-east-1",
    )
    runtime = MagicMock()
    runtime.converse_stream.return_value = {
        "stream": iter([{"throttlingException": {"message": "Try again later"}}])
    }
    with (
        patch("AWS.backend.bedrock_converse.boto3.client", return_value=runtime),
        patch(
            "AWS.backend.bedrock_converse.resolve_inference_profile",
            return_value="global.openai.test-profile",
        ),
    ):
        client = BedrockConverseClient(credentials)
        with pytest.raises(RuntimeError, match="throttlingException"):
            with client.messages.stream(
                model="openai.test", max_tokens=100, messages=[]
            ) as stream:
                stream.get_final_message()


def _cache_request():
    return {
        "model": "openai.test",
        "max_tokens": 100,
        "system": [
            {
                "type": "text",
                "text": "You are a coding agent.",
                "cache_control": {"type": "ephemeral"},
            }
        ],
        "messages": [{"role": "user", "content": [{"type": "text", "text": "Hi"}]}],
    }


def test_converse_retries_without_cache_point_when_model_rejects_it():
    credentials = BedrockCredentials.from_values(
        access_key="AKIATEST",
        secret_key="not-a-real-secret",
        region="us-east-1",
    )
    success = {
        "output": {"message": {"content": [{"text": "done"}]}},
        "stopReason": "end_turn",
        "usage": {"inputTokens": 4, "outputTokens": 2},
    }
    runtime = MagicMock()
    runtime.converse.side_effect = [
        Exception("ValidationException: This model doesn't support the cachePoint block."),
        success,
        success,
    ]
    with (
        patch("AWS.backend.bedrock_converse.boto3.client", return_value=runtime),
        patch(
            "AWS.backend.bedrock_converse.resolve_inference_profile",
            return_value="us.openai.test-profile",
        ),
    ):
        client = BedrockConverseClient(credentials)
        assert client.messages.create(**_cache_request()).content[0].text == "done"
        client.messages.create(**_cache_request())

    assert runtime.converse.call_count == 3
    first, retry, later = (call.kwargs for call in runtime.converse.call_args_list)
    assert {"cachePoint": {"type": "default"}} in first["system"]
    assert all("cachePoint" not in block for block in retry["system"])
    # The rejection is remembered, so a later turn does not re-pay the failure.
    assert all("cachePoint" not in block for block in later["system"])


def test_cache_fallback_does_not_mask_unrelated_validation_errors():
    credentials = BedrockCredentials.from_values(
        access_key="AKIATEST",
        secret_key="not-a-real-secret",
        region="us-east-1",
    )
    runtime = MagicMock()
    runtime.converse.side_effect = Exception(
        "ValidationException: messages.0: all messages must have non-empty content"
    )
    with (
        patch("AWS.backend.bedrock_converse.boto3.client", return_value=runtime),
        patch(
            "AWS.backend.bedrock_converse.resolve_inference_profile",
            return_value="us.openai.test-profile",
        ),
    ):
        client = BedrockConverseClient(credentials)
        with pytest.raises(Exception, match="non-empty content"):
            client.messages.create(**_cache_request())

    # No silent retry: the turn fails on the real error instead of being
    # reclassified as a prompt-caching problem.
    assert runtime.converse.call_count == 1


def _blocked_ddg_page():
    return '<html><form id="challenge-form">captcha</form></html>'


def _rss(items):
    entries = "".join(
        f"<item><title>{title}</title><link>{link}</link>"
        f"<description>{description}</description></item>"
        for title, link, description in items
    )
    return f'<?xml version="1.0"?><rss><channel>{entries}</channel></rss>'


class _FakeResponse:
    def __init__(self, body):
        self._body = body.encode("utf-8") if isinstance(body, str) else body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _limit=-1):
        return self._body


def test_unrelated_search_results_are_not_presented_as_answers():
    """A blocked primary provider must not degrade into confident noise.

    Observed live: DuckDuckGo answered with its block page, and the Bing RSS
    fallback answered "mini-swe-agent SWE-bench agent scaffold" with MINI car
    dealership pages, which were returned as authoritative search results.
    """
    executor = MCPToolExecutor(log_callback=lambda _message: None)
    junk = _rss([
        ("MINI India: The Official website",
         "https://www.mini.in/en_IN/home.html",
         "Check out the MINI range and book a test drive."),
        ("Mini - Wikipedia",
         "https://en.wikipedia.org/wiki/Mini",
         "The Mini is a two-door, four-seat small car."),
    ])
    with patch(
        "urllib.request.urlopen",
        side_effect=[_FakeResponse(_blocked_ddg_page()), _FakeResponse(junk)],
    ):
        output = executor._tool_web_search("mini-swe-agent SWE-bench agent scaffold", 5)

    assert "mini.in" not in output
    assert "Official website" not in output
    assert "unrelated to the query" in output
    # The model must be told not to fabricate an answer from the failure.
    assert "Do not answer from guesswork" in output


def test_relevant_search_results_are_kept_and_ranked_by_match_strength():
    executor = MCPToolExecutor(log_callback=lambda _message: None)
    mixed = _rss([
        ("agent scaffold notes", "https://example.org/notes", "Assorted notes."),
        ("mini-SWE-agent scaffold", "https://example.org/mini",
         "Scores on SWE-bench Verified in 100 lines of Python."),
    ])
    with patch(
        "urllib.request.urlopen",
        side_effect=[_FakeResponse(_blocked_ddg_page()), _FakeResponse(mixed)],
    ):
        output = executor._tool_web_search("swe bench agent scaffold python", 5)

    assert "Source: Bing RSS" in output
    assert output.index("mini-SWE-agent scaffold") < output.index("agent scaffold notes")


def test_search_query_terms_ignore_stopwords_and_punctuation():
    executor = MCPToolExecutor(log_callback=lambda _message: None)
    assert executor._query_terms("How do I fix the SSL error in urllib?") == [
        "fix", "ssl", "error", "urllib",
    ]


def test_one_incidental_word_does_not_make_a_long_query_relevant():
    executor = MCPToolExecutor(log_callback=lambda _message: None)
    results = [{
        "title": "arXiv.org e-Print archive",
        "url": "https://arxiv.org/",
        "snippet": "An open-access archive for scholarly articles in physics, "
                   "mathematics and electrical engineering.",
    }]
    assert executor._rank_relevant_results(
        results, "arxiv agentic software engineering llm agent survey compaction"
    ) == []


def test_short_queries_are_not_over_filtered():
    executor = MCPToolExecutor(log_callback=lambda _message: None)
    results = [{
        "title": "asyncio timeouts",
        "url": "https://docs.python.org/3/library/asyncio-task.html",
        "snippet": "Waiting with timeouts.",
    }]
    assert len(executor._rank_relevant_results(results, "python asyncio")) == 1


def test_fetched_pages_honour_declared_charset_instead_of_assuming_utf8():
    """cp1252 documentation must not lose its punctuation.

    Force-decoding every page as UTF-8 with errors="ignore" silently deletes
    the curly quotes and em dashes documentation sites use, so the model reads
    corrupted source text.
    """
    executor = MCPToolExecutor(log_callback=lambda _message: None)
    smart = "Anthropic\u2019s \u201ccontext engineering\u201d \u2014 notes"

    assert executor._decode_page(smart.encode("cp1252"), "windows-1252") == smart
    assert executor._decode_page(smart.encode("utf-8"), "utf-8") == smart
    assert executor._decode_page(smart.encode("utf-8"), None) == smart
    # An unusable declared charset must fall through, not raise.
    assert executor._decode_page(smart.encode("utf-8"), "not-a-charset") == smart
    # The meta tag is used when the header omits the charset.
    meta = (
        b'<html><head><meta charset="windows-1252"></head><body>'
        + smart.encode("cp1252")
        + b"</body></html>"
    )
    assert smart in executor._decode_page(meta, None)


def test_build_status_reports_stale_when_sources_change_on_disk(monkeypatch):
    """An edit on disk must be visible as staleness in the running process.

    PROTOCOL_VERSION only changes when the wire format does, so an ordinary bug
    fix leaves a long-lived server serving the old code with no outward sign.
    """
    import AWS.web_server as web_server

    data_dir = Path("AWS/.data")
    data_dir.mkdir(parents=True, exist_ok=True)
    source = data_dir / f".build-status-{uuid4().hex}.py"
    try:
        source.write_text("x = 1\n", encoding="utf-8")
        monkeypatch.setattr(web_server, "APP_DIR", data_dir)
        monkeypatch.setattr(web_server, "_SOURCE_PATTERNS", (source.name,))

        running = web_server._source_fingerprint()
        monkeypatch.setattr(web_server, "RUNNING_BUILD", running)

        fresh = web_server.build_status()
        assert fresh["stale"] is False
        assert fresh["build"] == fresh["diskBuild"] == running

        source.write_text(
            "x = 2  # the fix that is on disk but not in memory\n", encoding="utf-8"
        )

        stale = web_server.build_status()
        assert stale["stale"] is True
        assert stale["build"] == running
        assert stale["diskBuild"] != running
    finally:
        source.unlink(missing_ok=True)


def test_health_endpoint_publishes_the_running_build():
    from fastapi.testclient import TestClient

    with TestClient(app, base_url="http://127.0.0.1") as client:
        payload = client.get("/health").json()

    assert payload["ok"] is True
    assert payload["stale"] is False
    assert payload["build"] == payload["diskBuild"]
    assert len(payload["build"]) == 12


def test_local_ui_exposes_the_stale_build_notice():
    """The restart warning must stay wired across html, js and css."""
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        html = client.get("/").text
        javascript = client.get("/static/app.js").text
        stylesheet = client.get("/static/style.css").text

    assert 'id="stale-build"' in html
    assert 'id="stale-build-dismiss"' in html
    # The notice must be an overlay, not a child of the two-row shell grid,
    # or auto-placement pushes the sidebar out of its row.
    assert html.index('id="stale-build"') > html.index('id="toast-region"')
    assert "applyBuildStatus" in javascript
    assert "pollBuildStatus" in javascript
    assert "/health" in javascript
    assert ".stale-build" in stylesheet


def test_attachment_limits_and_types_are_validated():
    assert _validated_attachments([{"kind": "text", "name": "a.py", "text": "print(1)"}]) == [
        {"kind": "text", "name": "a.py", "text": "print(1)"}
    ]
    with pytest.raises(ValueError, match="Unsupported attachment kind"):
        _validated_attachments([{"kind": "executable", "name": "bad.exe"}])
    with pytest.raises(ValueError, match="valid base64"):
        _validated_attachments([
            {"kind": "image", "name": "bad.png", "media_type": "image/png", "data": "%%%"}
        ])
    with patch("AWS.web_server.MAX_TOTAL_ATTACHMENT_CHARS", 5):
        with pytest.raises(ValueError, match="combined attachments"):
            _validated_attachments([
                {"kind": "text", "name": "one.txt", "text": "123"},
                {"kind": "text", "name": "two.txt", "text": "456"},
            ])


def test_text_and_image_attachments_reach_model_context():
    agent = AgentCore(client=MagicMock(), tool_executor=MagicMock(), mcp_tools=[])

    agent.add_user_message(
        "Review both files",
        attachments=[
            {"kind": "text", "name": "demo.py", "text": "print('hello')"},
            {
                "kind": "image",
                "name": "screen.png",
                "media_type": "image/png",
                "data": "aGVsbG8=",
            },
        ],
    )

    content = agent.messages[-1]["content"]
    assert content[0]["type"] == "text"
    assert "demo.py" in content[0]["text"]
    assert "print('hello')" in content[0]["text"]
    assert content[1]["type"] == "image"
    assert content[1]["source"]["data"] == "aGVsbG8="
    assert content[2]["text"] == "[Attached image: screen.png]"
    assert content[3]["text"] == "Review both files"


def test_session_id_cannot_be_used_as_a_path():
    unsafe = _safe_session_id("../../outside")
    assert ".." not in unsafe
    assert "/" not in unsafe
    with pytest.raises(ValueError, match="Invalid chat session ID"):
        _validated_session_id("../../outside")


def test_file_tools_report_successful_text_changes():
    changes = []
    sandbox = Path("AWS/.data") / f"file-change-test-{uuid4().hex}"
    target = sandbox / "sample.py"
    sandbox.mkdir(parents=True)
    try:
        executor = MCPToolExecutor(
            sandbox_root=str(sandbox),
            file_change_callback=lambda path, old, new, action: changes.append(
                (Path(path), old, new, action)
            ),
        )

        assert executor.execute("write_file", {"path": str(target.resolve()), "content": "one\ntwo\n"}).startswith("Successfully")
        assert executor.execute(
            "edit_file",
            {"path": str(target.resolve()), "old_text": "two", "new_text": "changed\nthree"},
        ).startswith("Successfully")
        assert executor.execute("delete_path", {"path": str(target.resolve())}).startswith("Successfully")

        assert [change[3] for change in changes] == ["Create", "Edit", "Delete"]
        assert changes[0][1:] == ("", "one\ntwo\n", "Create")
        assert tuple(value.replace("\r\n", "\n") for value in changes[1][1:3]) == (
            "one\ntwo\n",
            "one\nchanged\nthree\n",
        )
        assert changes[2][1:3] == ("one\nchanged\nthree\n", "")
    finally:
        target.unlink(missing_ok=True)
        sandbox.rmdir()


def test_turn_file_change_event_uses_net_diff_from_first_edit():
    workspace = Path.cwd()
    target = workspace / "sample.py"
    session = WebAgentSession.__new__(WebAgentSession)
    session.workspace = workspace
    session._turn_file_changes = {}
    events = []
    session.emit = events.append

    session._report_file_change(str(target), "one\ntwo\n", "one\nchanged\n", "Edit")
    session._report_file_change(str(target), "one\nchanged\n", "one\nchanged\nthree\n", "Edit")

    assert _line_change_counts("one\ntwo\n", "one\nchanged\nthree\n") == (2, 1)
    assert events[-1] == {
        "type": "file_changed",
        "path": "sample.py",
        "additions": 2,
        "deletions": 1,
        "action": "edit",
        "changed": True,
    }


def test_python_checker_is_read_only_relative_and_skips_virtualenvs():
    sandbox = Path("AWS/.data") / f"python-check-test-{uuid4().hex}"
    environment = sandbox / ".venv"
    sandbox.mkdir(parents=True)
    environment.mkdir()
    good = sandbox / "good.py"
    bad = sandbox / "bad.py"
    ignored = environment / "ignored.py"
    marker = sandbox / "must-not-exist.txt"
    good.write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('executed')\n",
        encoding="utf-8",
    )
    bad.write_text("def broken(:\n    pass\n", encoding="utf-8")
    ignored.write_text("def ignored(:\n", encoding="utf-8")
    try:
        executor = MCPToolExecutor(sandbox_root=str(sandbox))
        result = json.loads(executor.execute("check_python", {"path": "."}))

        assert result["ok"] is False
        assert result["checked_files"] == 2
        assert len(result["errors"]) == 1
        assert result["errors"][0]["file"] == "bad.py"
        assert not marker.exists()
    finally:
        marker.unlink(missing_ok=True)
        good.unlink(missing_ok=True)
        bad.unlink(missing_ok=True)
        ignored.unlink(missing_ok=True)
        environment.rmdir()
        sandbox.rmdir()


def test_python_write_reports_syntax_failure_immediately():
    sandbox = Path("AWS/.data") / f"python-write-test-{uuid4().hex}"
    sandbox.mkdir(parents=True)
    target = sandbox / "broken.py"
    try:
        executor = MCPToolExecutor(sandbox_root=str(sandbox))
        result = executor.execute(
            "write_file",
            {"path": "broken.py", "content": "def broken(:\n    pass\n"},
        )

        assert "Successfully wrote" in result
        assert "Python syntax check: FAILED" in result
        assert "SyntaxError" in result
    finally:
        target.unlink(missing_ok=True)
        sandbox.rmdir()


def test_python_runner_uses_argument_list_workspace_and_project_interpreter():
    sandbox = Path("AWS/.data") / f"python-run-test-{uuid4().hex}"
    interpreter = sandbox / ".venv" / ("Scripts/python.exe" if __import__("os").name == "nt" else "bin/python")
    script = sandbox / "runner.py"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_text("", encoding="utf-8")
    script.write_text("print('ok')\n", encoding="utf-8")
    try:
        executor = MCPToolExecutor(sandbox_root=str(sandbox))
        completed = SimpleNamespace(stdout="ok\n", stderr="", returncode=0)
        with patch.object(executor, "_run_cancellable_process", return_value=completed) as run:
            result = executor.execute(
                "run_python_and_fix",
                {"script_path": "runner.py", "args": '--name "Jane Doe"'},
            )

        command = run.call_args.args[0]
        assert command[0] == str(interpreter.resolve())
        assert command[-2:] == ["--name", "Jane Doe"]
        assert run.call_args.kwargs["shell"] is False
        assert Path(run.call_args.kwargs["cwd"]) == sandbox.resolve()
        assert "EXIT CODE: 0" in result
    finally:
        script.unlink(missing_ok=True)
        interpreter.unlink(missing_ok=True)
        interpreter.parent.rmdir()
        interpreter.parent.parent.rmdir()
        sandbox.rmdir()


def test_python_symbol_index_finds_qualified_symbols_without_importing():
    sandbox = Path("AWS/.data") / f"symbol-index-test-{uuid4().hex}"
    source = sandbox / "service.py"
    ignored = sandbox / ".venv" / "ignored.py"
    ignored.parent.mkdir(parents=True)
    source.write_text(
        'class MailService:\n'
        '    """Handles mail."""\n'
        '    async def extract(self, message_id: str) -> dict:\n'
        '        return {}\n',
        encoding="utf-8",
    )
    ignored.write_text("def extract():\n    pass\n", encoding="utf-8")
    try:
        executor = MCPToolExecutor(sandbox_root=str(sandbox))
        result = json.loads(executor.execute(
            "inspect_python_symbols", {"path": ".", "query": "extract"}
        ))

        assert result["parse_errors"] == []
        assert result["files_scanned"] == 1
        assert [item["name"] for item in result["symbols"]] == ["MailService.extract"]
        assert result["symbols"][0]["kind"] == "async function"
        assert "message_id: str" in result["symbols"][0]["signature"]
    finally:
        source.unlink(missing_ok=True)
        ignored.unlink(missing_ok=True)
        ignored.parent.rmdir()
        sandbox.rmdir()


def test_create_delete_and_move_all_require_file_approval():
    sandbox = Path("AWS/.data") / f"file-approval-test-{uuid4().hex}"
    source = sandbox / "source.py"
    sandbox.mkdir(parents=True)
    source.write_text("original\n", encoding="utf-8")
    try:
        requests = []
        executor = MCPToolExecutor(
            sandbox_root=str(sandbox),
            file_permission_callback=lambda *args: requests.append(args) or False,
        )

        create_result = executor.execute("create_directory", {"path": "new-folder"})
        delete_result = executor.execute("delete_path", {"path": "source.py"})
        move_result = executor.execute(
            "move_path", {"source": "source.py", "destination": "moved.py"}
        )

        assert "rejected" in create_result.lower()
        assert "rejected" in delete_result.lower()
        assert "rejected" in move_result.lower()
        assert not (sandbox / "new-folder").exists()
        assert source.read_text(encoding="utf-8") == "original\n"
        assert not (sandbox / "moved.py").exists()
        assert [request[3] for request in requests] == [
            "Create directory", "Delete file", "Move or rename"
        ]
    finally:
        source.unlink(missing_ok=True)
        sandbox.rmdir()


def test_atomic_write_does_not_truncate_original_on_replace_failure():
    sandbox = Path("AWS/.data") / f"atomic-write-test-{uuid4().hex}"
    target = sandbox / "important.py"
    sandbox.mkdir(parents=True)
    target.write_text("original\n", encoding="utf-8")
    try:
        executor = MCPToolExecutor(sandbox_root=str(sandbox))
        with patch("AWS.backend.tool_executor.os.replace", side_effect=OSError("disk error")):
            result = executor.execute(
                "write_file", {"path": "important.py", "content": "replacement\n"}
            )

        assert "disk error" in result
        assert target.read_text(encoding="utf-8") == "original\n"
        assert list(sandbox.glob(".important.py.*.tmp")) == []
    finally:
        target.unlink(missing_ok=True)
        sandbox.rmdir()


def test_session_save_does_not_truncate_history_on_replace_failure():
    sandbox = Path("AWS/.data") / f"atomic-session-test-{uuid4().hex}"
    target = sandbox / "chat.json"
    sandbox.mkdir(parents=True)
    target.write_text('[{"role":"user","content":"original"}]', encoding="utf-8")
    try:
        agent = AgentCore(client=MagicMock(), tool_executor=MagicMock(), mcp_tools=[])
        agent.set_session_file(str(target))
        agent.messages = [{"role": "user", "content": "replacement"}]
        with patch("AWS.backend.agent_core.os.replace", side_effect=OSError("disk error")):
            agent.save_session()

        assert json.loads(target.read_text(encoding="utf-8"))[0]["content"] == "original"
        assert list(sandbox.glob(".chat-*.tmp")) == []
    finally:
        target.unlink(missing_ok=True)
        sandbox.rmdir()


def test_process_output_is_bounded_but_keeps_head_and_tail():
    oversized = "HEAD" + ("x" * 120_000) + "TAIL"
    output = MCPToolExecutor._bounded_process_output(oversized)

    assert output.startswith("HEAD")
    assert output.endswith("TAIL")
    assert "output characters omitted" in output
    assert len(output) < len(oversized)


def test_stop_keeps_agent_busy_until_worker_has_really_finished():
    executor = MagicMock()
    agent = AgentCore(client=MagicMock(), tool_executor=executor, mcp_tools=[])
    started = threading.Event()
    release = threading.Event()
    completed = threading.Event()

    def controlled_loop(*_args, **_kwargs):
        started.set()
        assert release.wait(2)

    with patch.object(agent, "_process_loop", side_effect=controlled_loop):
        agent.process_async(
            "model", 1000, 0.0,
            MagicMock(), MagicMock(), MagicMock(), MagicMock(), completed.set,
        )
        assert started.wait(2)
        agent.stop_processing()
        assert agent.is_busy is True
        executor.cancel_current_process.assert_called_once_with()
        release.set()
        assert completed.wait(2)
        assert agent.is_busy is False


def test_web_stop_waits_for_worker_completion_before_done_event():
    session = WebAgentSession.__new__(WebAgentSession)
    session.agent = MagicMock()
    session.agent.is_busy = True
    session._permission_lock = threading.Lock()
    session._pending = {}
    events = []
    session.emit = events.append

    session.stop()

    session.agent.stop_processing.assert_called_once_with()
    assert {"type": "done"} not in events


def test_source_search_is_workspace_relative_and_skips_virtualenv():
    sandbox = Path("AWS/.data") / f"search-test-{uuid4().hex}"
    environment = sandbox / ".venv"
    sandbox.mkdir(parents=True)
    environment.mkdir()
    source = sandbox / "source.py"
    ignored = environment / "ignored.py"
    source.write_text("def target_symbol():\n    return 1\n", encoding="utf-8")
    ignored.write_text("def target_symbol():\n    return 2\n", encoding="utf-8")
    try:
        executor = MCPToolExecutor(sandbox_root=str(sandbox))
        result = executor.execute(
            "search_in_files",
            {"directory": ".", "query": "target_symbol", "file_pattern": "*.py"},
        )

        assert "source.py:1" in result
        assert "ignored.py" not in result
        assert "1 files" in result
    finally:
        source.unlink(missing_ok=True)
        ignored.unlink(missing_ok=True)
        environment.rmdir()
        sandbox.rmdir()


def test_large_file_reads_are_contiguous_and_fit_the_model_tool_budget():
    sandbox = Path("AWS/.data") / f"read-page-test-{uuid4().hex}"
    sandbox.mkdir(parents=True)
    source = sandbox / "large.py"
    source.write_text(
        "\n".join(f"value_{index} = '{'x' * 80}'" for index in range(1, 1001)),
        encoding="utf-8",
    )
    try:
        executor = MCPToolExecutor(sandbox_root=str(sandbox))
        result = executor.execute("read_file", {"path": "large.py", "limit": 2000})
        numbered = [line for line in result.splitlines() if re.match(r"^\s*\d+\t", line)]
        numbers = [int(line.split("\t", 1)[0]) for line in numbered]

        assert numbers == list(range(1, len(numbers) + 1))
        assert len(numbers) < 1000
        assert "Call read_file again with offset=" in result
        assert AgentCore._truncate(result) == result
    finally:
        source.unlink(missing_ok=True)
        sandbox.rmdir()


def test_python_workflow_and_project_signals_are_in_the_prompt():
    assert "PYTHON ENGINEERING — PRIMARY WORKFLOW" in SYSTEM_PROMPT
    assert "check_python" in SYSTEM_PROMPT
    environment = build_environment_block(str(Path.cwd()))
    assert "Python project signals" in environment
    assert "Python validation order" in environment


def test_health_route_and_security_headers():
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        response = client.get("/health")
    payload = response.json()
    assert payload["ok"] is True
    assert payload["provider"] == "aws-bedrock"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-frame-options"] == "DENY"
    with TestClient(app) as client:
        assert client.get("/favicon.ico").status_code == 204


def test_local_ui_contains_chat_history_compaction_and_attachment_hooks():
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        html = client.get("/").text
        javascript = client.get("/static/app.js").text
        stylesheet = client.get("/static/style.css").text

    assert 'id="session-list"' in html
    assert 'id="new-chat-button"' in html
    assert 'id="compact-button"' in html
    assert 'id="context-count"' in html
    assert 'id="context-meter-fill"' in html
    assert 'id="context-threshold"' in html
    assert 'id="agent-access-button"' in html
    assert 'id="send-button"' in html
    assert 'id="clear-button"' not in html
    assert 'id="stop-button"' not in html
    assert html.count('class="panel-section slide-panel"') == 2
    assert 'id="max-tokens"' not in html
    assert 'id="temperature"' not in html
    assert "renderSentAttachments" in javascript
    assert "showCompactionProgress" in javascript
    assert "addCompactionResult" in javascript
    assert 'className = "compaction-card-body"' in javascript
    assert 'className = "compaction-toggle"' in javascript
    assert 'toggle.setAttribute("aria-expanded", String(expanded))' in javascript
    assert "setExpanded(false)" in javascript
    assert "summaryRendered" in javascript
    assert "linkifyFileReferences(body)" in javascript
    assert "vscode://file/" in javascript
    assert 'addEventListener("dblclick"' in javascript
    assert "startSessionRename" in javascript
    assert "handleSendAction" in javascript
    assert "stop-indicator" in javascript
    assert "assistant_work" in javascript
    assert 'case "assistant_delta"' in javascript
    assert "document.createTextNode(text)" in javascript
    assert "assistant_partial" in javascript
    assert "Waiting for Bedrock" in javascript
    assert "Preparing final answer" in javascript
    assert "renderTokenUsage" in javascript
    assert "saveUsageSnapshot" in javascript
    assert "cacheReadTokens" in javascript
    assert "cacheWriteTokens" in javascript
    assert "work-group" in javascript
    assert "toolResultFailed" in javascript
    assert "edited-files-card" in javascript
    assert 'case "file_changed"' in javascript
    assert 'type: "edited_files"' in javascript
    assert 'type: "compaction"' in javascript
    assert 'type: "compact"' in javascript
    assert 'type: "delete_session"' in javascript
    assert 'type: "set_agent_access"' in javascript
    assert "--chat-max-width: 1320px" in stylesheet
    assert "calc((100% - var(--chat-max-width)) / 2)" in stylesheet
    assert ".compaction-card.minimized" in stylesheet
    assert ".compaction-card-body[hidden]" in stylesheet


def test_local_websocket_accepts_runtime_aws_credentials():
    from fastapi.testclient import TestClient

    fake_client = object()
    store = MagicMock()
    store.load.return_value = None
    with (
        patch("AWS.web_server.create_bedrock_client", return_value=fake_client) as constructor,
        patch("AWS.web_server.CREDENTIAL_STORE", store),
        patch("AWS.web_server.WebAgentSession._discover_models"),
        patch("AWS.web_server._pick_workspace_directory", return_value=str(Path.cwd())),
    ):
        with TestClient(app, base_url="http://127.0.0.1") as client:
            with client.websocket_connect(
                "/ws?session_id=01234567-89ab-cdef-0123-456789abcdef",
                headers={"host": "127.0.0.1", "origin": "http://127.0.0.1"},
            ) as websocket:
                ready = websocket.receive_json()
                assert ready["type"] == "ready"
                assert ready["protocolVersion"] >= 6
                websocket.send_json(
                    {
                        "type": "connect",
                        "accessKey": "AKIATEST",
                        "secretKey": "not-a-real-secret",
                        "region": "ap-south-1",
                        "workspace": str(Path.cwd()),
                    }
                )
                # A workspace event is emitted before the connection event.
                assert websocket.receive_json()["type"] == "workspace"
                connected = websocket.receive_json()
                assert connected == {
                    "type": "connected",
                    "region": "ap-south-1",
                    "authMode": "saved access key",
                    "restored": False,
                }
                websocket.send_json({"type": "pick_workspace"})
                assert websocket.receive_json() == {"type": "workspace_picker", "open": True}
                assert websocket.receive_json() == {
                    "type": "workspace",
                    "path": str(Path.cwd().resolve()),
                }
                assert websocket.receive_json() == {
                    "type": "workspace_picker",
                    "open": False,
                    "cancelled": False,
                }

    credentials = constructor.call_args.args[0]
    assert credentials.access_key == "AKIATEST"
    assert credentials.secret_key == "not-a-real-secret"
    store.save.assert_called_once_with(credentials)


def test_local_websocket_restores_saved_keys_automatically():
    from fastapi.testclient import TestClient

    credentials = BedrockCredentials.from_values(
        access_key="AKIAREMEMBERED",
        secret_key="remembered-secret",
        region="us-east-1",
    )
    store = MagicMock()
    store.load.return_value = credentials
    with (
        patch("AWS.web_server.create_bedrock_client", return_value=object()),
        patch("AWS.web_server.CREDENTIAL_STORE", store),
        patch("AWS.web_server.WebAgentSession._discover_models"),
    ):
        with TestClient(app, base_url="http://127.0.0.1") as client:
            with client.websocket_connect(
                "/ws?session_id=fedcba98-7654-3210-fedc-ba9876543210",
                headers={"host": "127.0.0.1", "origin": "http://127.0.0.1"},
            ) as websocket:
                assert websocket.receive_json()["type"] == "ready"
                assert websocket.receive_json() == {
                    "type": "connected",
                    "region": "us-east-1",
                    "authMode": "remembered access key",
                    "restored": True,
                }


def test_local_websocket_deletes_a_saved_chat_session():
    from fastapi.testclient import TestClient

    target_id = str(uuid4())
    current_id = str(uuid4())
    target = Path("AWS/.data/sessions") / f"{target_id}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("[]", encoding="utf-8")
    store = MagicMock()
    store.load.return_value = None
    try:
        with patch("AWS.web_server.CREDENTIAL_STORE", store):
            with TestClient(app, base_url="http://127.0.0.1") as client:
                with client.websocket_connect(
                    f"/ws?session_id={current_id}",
                    headers={"host": "127.0.0.1", "origin": "http://127.0.0.1"},
                ) as websocket:
                    assert websocket.receive_json()["type"] == "ready"
                    websocket.send_json({"type": "delete_session", "sessionId": target_id})
                    assert websocket.receive_json() == {
                        "type": "session_deleted",
                        "sessionId": target_id,
                    }
        assert not target.exists()
    finally:
        target.unlink(missing_ok=True)


def test_agent_access_toggle_is_session_scoped_and_agent_mode_only():
    from fastapi.testclient import TestClient

    def receive_type(websocket, event_type):
        for _ in range(5):
            event = websocket.receive_json()
            if event["type"] == event_type:
                return event
        pytest.fail(f"Did not receive {event_type!r}")

    store = MagicMock()
    store.load.return_value = None
    with patch("AWS.web_server.CREDENTIAL_STORE", store):
        with TestClient(app, base_url="http://127.0.0.1") as client:
            with client.websocket_connect(
                f"/ws?session_id={uuid4()}",
                headers={"host": "127.0.0.1", "origin": "http://127.0.0.1"},
            ) as websocket:
                ready = websocket.receive_json()
                assert ready["agentAccess"] is False

                websocket.send_json(
                    {"type": "set_agent_access", "enabled": True, "mode": "agent"}
                )
                assert receive_type(websocket, "agent_access") == {
                    "type": "agent_access",
                    "enabled": True,
                }

                websocket.send_json(
                    {"type": "set_agent_access", "enabled": True, "mode": "ask"}
                )
                error = receive_type(websocket, "error")
                assert error["type"] == "error"
                assert "only be enabled in Agent mode" in error["message"]

                websocket.send_json(
                    {"type": "set_agent_access", "enabled": False, "mode": "ask"}
                )
                assert receive_type(websocket, "agent_access") == {
                    "type": "agent_access",
                    "enabled": False,
                }
