# Owner guide — sealing the team API key (do NOT share this workflow with the team)

The extension ships with the Anthropic API key and endpoint **encrypted** inside
the `.vsix` (`sealed-credentials.json`, AES-256-GCM). Teammates install the
`.vsix` and it connects automatically — there is no API key or endpoint field
anywhere in the UI or in VS Code settings, only the model dropdown.

## Build a sealed .vsix (one time, or whenever you rotate the key)

Open a terminal in the `vscode-extension` folder and run:

```
npm run compile     # 1. build the extension code (needed once before sealing)
npm run seal        # 2. asks for your API key (typing is hidden) and endpoint
npm run package     # 3. builds ai-coding-agent-<version>.vsix with the sealed key inside
```

- In step 2, type/paste the key directly into the terminal prompt — it is
  masked with `*`, never echoed, and never written anywhere in plain text.
- For the endpoint prompt, press Enter to use the default
  `https://api.anthropic.com`, or type your gateway URL.
- Step 3 produces the `.vsix` file. **That file is the only thing you share
  with the team** (they install it via `Extensions → … → Install from VSIX`).

## Rotating / revoking the key

1. Create a new key in the Anthropic console and disable the old one.
2. Re-run `npm run seal` and `npm run package`.
3. Share the new `.vsix`; installing it replaces the old one.

## Security notes — please read once

- The key is encrypted at rest and never displayed, logged, or stored in
  plain text on any machine. Teammates cannot see it in the UI or settings.
- Hard limit to be aware of: any app that calls Anthropic directly must hold
  the decrypted key in memory while running. A determined engineer who unpacks
  the `.vsix` and studies the code could reconstruct it. This design protects
  against casual exposure, not a malicious insider — for that, the key must
  live on a proxy server you control instead of in the extension.
- Watch usage in the Anthropic console; rotate immediately if it looks wrong.
- Do **not** commit `sealed-credentials.json` to a public repository. It is
  encrypted, but there is no reason to publish it.

## Developer fallback (no sealed file)

If `sealed-credentials.json` is absent (e.g. running from this repo in dev
mode), the Python backend falls back to the `ANTHROPIC_API_KEY` environment
variable or a `.env` file — same behavior as before.
