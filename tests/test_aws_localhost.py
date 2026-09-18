import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
import pytest

from AWS.backend.agent_core import AgentCore
from AWS.backend.bedrock_converse import BedrockConverseClient
from AWS.backend.config import BedrockCredentials, create_bedrock_client
from AWS.backend.credential_store import SecureCredentialStore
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
    constructor.assert_called_once_with(
        aws_region="ap-south-1",
        aws_access_key="AKIATEST",
        aws_secret_key="not-a-real-secret",
    )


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
    client.messages.create.assert_called_once_with(model="test")
    executor.log.assert_called_once()


def test_context_compaction_summarizes_old_turns_and_keeps_latest_turn():
    response = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="Goal: finish the API refactor. Tests pass.")],
        usage=SimpleNamespace(input_tokens=120, output_tokens=25),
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
        "usage": {"inputTokens": 10, "outputTokens": 5},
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


def test_attachment_limits_and_types_are_validated():
    assert _validated_attachments([{"kind": "text", "name": "a.py", "text": "print(1)"}]) == [
        {"kind": "text", "name": "a.py", "text": "print(1)"}
    ]
    with pytest.raises(ValueError, match="Unsupported attachment kind"):
        _validated_attachments([{"kind": "executable", "name": "bad.exe"}])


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

        assert executor.execute("write_file", {"path": str(target), "content": "one\ntwo\n"}).startswith("Successfully")
        assert executor.execute(
            "edit_file",
            {"path": str(target), "old_text": "two", "new_text": "changed\nthree"},
        ).startswith("Successfully")
        assert executor.execute("delete_path", {"path": str(target)}).startswith("Successfully")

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


def test_health_route_and_security_headers():
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        response = client.get("/health")
    assert response.json() == {"ok": True, "provider": "aws-bedrock"}
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-frame-options"] == "DENY"
    with TestClient(app) as client:
        assert client.get("/favicon.ico").status_code == 204


def test_local_ui_contains_chat_history_compaction_and_attachment_hooks():
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        html = client.get("/").text
        javascript = client.get("/static/app.js").text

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
    assert "linkifyFileReferences(body)" in javascript
    assert "vscode://file/" in javascript
    assert 'addEventListener("dblclick"' in javascript
    assert "startSessionRename" in javascript
    assert "handleSendAction" in javascript
    assert "stop-indicator" in javascript
    assert "assistant_work" in javascript
    assert "work-group" in javascript
    assert "edited-files-card" in javascript
    assert 'case "file_changed"' in javascript
    assert 'type: "edited_files"' in javascript
    assert 'type: "compaction"' in javascript
    assert 'type: "compact"' in javascript
    assert 'type: "delete_session"' in javascript
    assert 'type: "set_agent_access"' in javascript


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
                assert ready["protocolVersion"] >= 5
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
