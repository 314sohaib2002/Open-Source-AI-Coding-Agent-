# AWS Bedrock localhost UI

This folder contains a browser version of the desktop coding-agent GUI. It is
served only on `127.0.0.1` and uses the existing agent/tool backend in
`AWS/backend`.

## Start it

From the repository root:

```powershell
python -m pip install -r AWS/requirements.txt
powershell -ExecutionPolicy Bypass -File AWS/start_localhost.ps1
```

Then open <http://127.0.0.1:8765>. The launcher opens it automatically unless
you pass `-NoBrowser`.

You can also run it directly:

```powershell
python AWS/web_server.py --port 8765
```

## Connect to AWS

The connection panel accepts:

- AWS access key ID
- AWS secret access key

No profile, session-token, or default-chain authentication is used by this UI.
After the first connection, the key pair is encrypted with Windows DPAPI under
`AWS/.data/credentials.dpapi`. Only the same Windows user on the same computer
can decrypt it. Keys are never placed in browser storage, source files, logs,
exports, or chat sessions. Use **Forget saved keys** to remove the encrypted
copy and disconnect.

AWS validates the credentials on the first chat request. The identity needs
access to the chosen model/inference profile, including
`bedrock:InvokeModel` and `bedrock:InvokeModelWithResponseStream`. Model access
must also be enabled for the account and region.

If an AWS Organizations SCP denies only
`bedrock:InvokeModelWithResponseStream`, the agent automatically retries using
the non-streaming `bedrock:InvokeModel` action. An SCP that explicitly denies
both actions cannot be overridden by this application or by an IAM allow.

The model field is an editable dropdown. After connection it asks Bedrock for
the exact Anthropic foundation-model and inference-profile IDs available in
the selected region, including Sonnet or Opus releases exposed to the account.
It also accepts any exact ID pasted manually. The confirmed Sonnet 4.5 ID is
built in; newer requested presets are included only when their exact IDs are
provided through `BEDROCK_SONNET_5_MODEL_ID`, `BEDROCK_FABLE_5_1_MODEL_ID`, or
`BEDROCK_OPUS_5_MODEL_ID`. This avoids sending guessed IDs that Bedrock rejects.

Foundation models that do not support on-demand throughput are not offered as
selectable catalog entries. The app resolves a typed base model such as
`openai.gpt-6-astra` to a matching system inference profile when the AWS user
has `bedrock:ListInferenceProfiles`. Non-Anthropic models use Bedrock Converse;
Claude models continue to use the Anthropic Bedrock Messages API.

The default model can be overridden with `BEDROCK_MODEL_ID`; the default region
uses `AWS_REGION`/`AWS_DEFAULT_REGION` and otherwise falls back to `us-east-1`.

## Conversation context

The top bar and sidebar show the estimated active-context percentage and the
automatic-compaction threshold (100%). Use **Compact** (or enter `/compact`) to
ask the selected model for a durable continuation summary while keeping the
newest working turn verbatim. The resulting summary and before/after token
estimates are shown in a dedicated summary card. The readable browser transcript
is not removed. Long sessions are compacted automatically at the full displayed
working-context budget; summary input remains separately capped so the provider
has room to generate the continuation summary. A bounded trim is used only if
model compaction fails.

Messages use persistent role colours throughout the conversation: blue for
you, purple for the agent, teal for tools, amber for system notices, and red
for errors or denied actions.

In **Agent** mode, **Allow terminal + edits** can enable session-scoped automatic
approval for both terminal commands and file changes. Enabling it requires an
explicit confirmation. It is unavailable in Ask mode, turns off when switching
to Ask mode, and resets whenever the backend connection is recreated.

The left sidebar keeps up to 50 local chat entries. **New chat** creates a new
browser transcript and a separate server-side model-context file; selecting a
history entry reconnects to that chat. The delete button asks for confirmation,
then removes both the browser transcript and its backend context file. Sent attachments remain visible on the
user message (including an immediate image preview), while text contents and
image data are passed to the backend model context. Only attachment metadata is
saved in browser transcript history, avoiding large base64 images in storage.
Combined attachments are capped before transmission to prevent oversized model
requests. If browser storage fills, old tool traces are compacted first while
user messages, final answers, compaction summaries, and edited-file cards are
preserved.

Saved assistant blocks are normalized before every model request. This repairs
older sessions containing provider-only fields such as `parsed_output`, which
otherwise cause Bedrock's `Extra inputs are not permitted` 400 response. Restart
the localhost server once after upgrading so existing sessions load through the
repair path.

## Python coding workflow

The agent has a read-only AST symbol index (`inspect_python_symbols`) and syntax
checker (`check_python`). These inspect Python without importing application
modules, skip virtual environments and generated folders, and help the model
localize a change before reading or editing. Python execution uses the nearest
project virtual environment, an argument list instead of shell interpolation,
the selected workspace as its working directory, and bounded output. File and
session writes use atomic replacement so interruption cannot leave a partially
written file. **Stop** cancels the active terminal/Python process tree and keeps
the composer locked until the response worker has actually finished.

## Safety boundaries

- The server binds only to `127.0.0.1` and rejects non-loopback WebSocket
  origins.
- Saved AWS keys are protected by Windows DPAPI, not plaintext storage.
- File tools are restricted to the workspace shown in the sidebar.
- The workspace **Browse…** button opens the native Windows directory chooser;
  the path can still be edited manually when preferred.
- Terminal commands and file mutations require an in-browser approval.
- Ask mode exposes read-only tools only.
- Conversations are stored under `AWS/.data/`, which is ignored by Git.

The file-path sandbox and approval prompts are application safeguards, not an
operating-system security boundary. **Allow terminal + edits** permits commands
to run with the current Windows user's privileges. Use a disposable checkout,
container, VM, or restricted Windows account for untrusted repositories.
