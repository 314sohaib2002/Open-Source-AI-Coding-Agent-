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

## Response speed and streaming

Model text is streamed into the answer card as Bedrock generates it. Before the
first token arrives, the Agent work row shows how long the request has been
waiting for Bedrock. Tool calls show their own elapsed time. This works with
Claude's Messages stream and with the provider-neutral Bedrock
`converse_stream` API. If an organization policy blocks the streaming action,
the waiting timer remains visible and the complete answer appears when the
non-streaming fallback finishes.

Prompt caching is requested on the system prompt, tool schemas, and transcript
so a long tool loop does not re-pay for the whole context on every turn. On the
Converse path the marker is sent as a `cachePoint` block. Prompt-caching support
is model-specific, so a model that rejects the block is retried once without it
and is remembered for the rest of the connection; the rejection is paid once
rather than on every turn. Unrelated validation errors are never reclassified as
caching problems. The volatile workspace snapshot is placed after the message
cache boundary instead of inside the system prompt, so an edit no longer changes
the cached instruction prefix. The token indicator reports prompt-cache reads
and writes (`cache R` / `W`) alongside ordinary input and output tokens.

For lower end-to-end latency:

- Select a faster model (for example, an available Haiku-class model) for
  routine questions; reserve Sonnet/Opus-class models for harder changes.
- Use **Compact** when the context meter is high. A shorter prompt reduces
  time-to-first-token on every subsequent model turn.
- Choose an inference profile exposed in the model list. Cross-region system
  profiles can route around regional capacity pressure; compare them with a
  region-local profile when network latency matters.
- Keep attachments and terminal output focused. Large files and tool results
  increase both inference time and token cost.
- Enable **Allow terminal + edits** only for a trusted workspace when approval
  pauses, rather than Bedrock inference, are the source of elapsed time.

The shallow workspace context scan is cached between prompts and is rebuilt
when the workspace/date changes, a mutating agent tool runs, or the short cache
period expires.

When a model requests several independent filesystem, syntax, search, or web
reads in one response, the app runs up to four of them concurrently. Results are
still returned in the model's original order, and any batch containing a write,
command, unknown tool, or VBA read remains serial. Before model-based context
compaction, older successful read-only outputs are replaced by compact markers;
the eight newest local read results, every error, every mutation result, web
research, and VBA source are kept. A single long active tool run can be compacted
without dropping its original request or breaking tool-call/result pairs.
The three Excel/VBA tool schemas are exposed only when the workspace or recent
request mentions Office/VBA work, reducing the ordinary tool catalogue without
making those capabilities unavailable when they are relevant.

For genuinely multi-step work the agent can publish a bounded `update_plan`
with one active step and explicit pending/completed states. Its prompt tells the
model to use this only after focused exploration and only revise it when the
scope or status changes, avoiding bookkeeping loops on simple tasks. The final
verification guidance also asks the model to challenge its own patch for
regressions before answering.

Long agent requests receive a budget warning before the tool-turn safety limit.
At the limit, tools are disabled for one final model call so the app returns an
honest summary of completed, verified, and remaining work instead of ending on
a generic loop error. Repeated call/result cycles are detected separately;
changed tool output continues to count as progress.

Completed context-compaction cards are minimized to a one-line token summary by
default. Use **Show details**, then **Show compacted summary**, to inspect the
full handoff. The Markdown summary is rendered only when opened, which keeps
long chats and restored sessions responsive without deleting model context.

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

## Web research quality

`web_search` has no API key, so it tries DuckDuckGo first and falls back to
Bing's RSS endpoint. When the primary provider is blocked, that fallback matches
on keywords and can answer a different question entirely — a search for
`mini-swe-agent` returned MINI car dealerships. Results are therefore scored
against the query's topical terms and dropped when they do not address it; a
provider whose entire response is unrelated is treated as a failure so the next
provider is tried. If nothing relevant survives, the tool says so explicitly and
instructs the model not to answer from guesswork, because a confidently
irrelevant result is worse than no result: the model cannot tell it is noise.
Short queries keep a lower bar so they are not over-filtered.

`fetch_webpage` verifies TLS certificates, bounds one response to 4 MB, and
decodes using the charset the server declares, then the HTML `meta` tag, before
falling back to UTF-8. Assuming UTF-8 everywhere silently deleted the curly
quotes and em dashes that documentation sites use.

## Keeping the running server current

A long-lived server keeps serving the modules it imported at startup, so editing
`AWS/backend` has no effect until it restarts. The protocol-version check only
catches that when the wire format changes; an ordinary bug fix leaves the
version equal and the stale process indistinguishable from a current one. The
server therefore fingerprints the files it serves at import and re-reads them on
request, exposing `build`, `diskBuild`, and `stale` on `/health` and in the
initial WebSocket state. The UI polls this and shows a restart banner when the
code on disk no longer matches the code in memory, so a fix that exists in your
working tree is never mistaken for a fix that is running.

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
