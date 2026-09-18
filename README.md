# Open-Source-AI-Coding-Agent-
Ai coding agent 

## Embedded desktop credentials

For the desktop app only, put your credentials in `backend/config.py`:

```python
ANTHROPIC_API_KEY = "your-api-key"
ANTHROPIC_ENDPOINT = "https://your-endpoint.example.com"
```

The desktop app launched by `GUI.py` is fixed to `claude-sonnet-5`.

## AWS Bedrock localhost UI

A browser-based version with runtime AWS access-key/secret-key input is
available in [`AWS/README.md`](AWS/README.md). It binds to `127.0.0.1`, protects
remembered keys with Windows DPAPI, and reuses the coding-agent tools and
approval flow.

These credentials are embedded in distributed source code and executables and
can be recovered by recipients. Use a restricted, revocable key.
