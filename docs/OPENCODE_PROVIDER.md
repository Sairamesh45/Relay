# OpenCode Provider Integration Guide

Relay integrates **OpenCode Zen** (`opencode`) as a native upstream inference provider.

## Obtaining an OpenCode API Key

1. Sign in at [https://opencode.ai/auth](https://opencode.ai/auth) (OpenCode Console).
2. Generate an API key (`oc_sk_...`).
3. In Relay, open **Providers → Connect a provider**, select **OpenCode**, paste your key, and click **Validate and connect**.

## Supported Protocols & Model Discovery

- **Base URL:** `https://opencode.ai/zen/v1`
- **Authentication:** `Authorization: Bearer <OPENCODE_API_KEY>`
- **Model Discovery:** `GET https://opencode.ai/zen/v1/models`
- **Protocol Filtering:** OpenCode Zen's catalog includes models across multiple protocols (`chat-completions`, `messages`, `responses`, `generate-content`, `embeddings`, `images`, `videos`, `transcriptions`, `live`, `systemone`). Relay **only advertises and routes models that explicitly support `chat-completions`** in their `api` metadata.
- **Model Naming Convention:** `opencode:<model-id>` (for example, `opencode:big-pickle`, `opencode:deepseek-v4.1-flash-free`, `opencode:deepseek-v4-pro`).

## Free vs. Paid / OpenCode Go Restrictions

- The 10 free-tier models registered in Relay's `opencode` free-only allowlist (`big-pickle`, `deepseek-v4.1-flash-free`, `flint-40b-free`, `hy4-flash-free`, `iceman-free`, `mimo-v2.6-flash-free`, `nemotron-3.5-lightning-free`, `nemotron-3.5-super-vl-free`, `seaglass-alpha-free`, `tidepool-alpha-free`) are eligible for **Free models only** virtual keys when available and using `chat-completions`. Paid variants (such as `deepseek-v4.1-flash`) are excluded.
- Note: OpenCode Zen enforces `FreeUsageLimitError` (HTTP 429) on free models when used outside the OpenCode client or past the free limit; paid/OpenCode Go accounts are required for higher/paid usage.

## Example Requests

### curl
```bash
curl https://api.relayapi.site/v1/chat/completions \
  -H "Authorization: Bearer <YOUR_RELAY_VIRTUAL_KEY>" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "opencode:big-pickle",
    "messages": [{"role": "user", "content": "Say ok"}],
    "max_tokens": 16
  }'
```

### Python (OpenAI SDK)
```python
from openai import OpenAI

client = OpenAI(
    base_url="https://api.relayapi.site/v1",
    api_key="<YOUR_RELAY_VIRTUAL_KEY>",
)
resp = client.chat.completions.create(
    model="opencode:big-pickle",
    messages=[{"role": "user", "content": "Say ok"}],
    max_tokens=16,
)
print(resp.choices[0].message.content)
```

## Troubleshooting

- **HTTP 401 (`Invalid credential`):** Verify your OpenCode API key at `https://opencode.ai/auth`.
- **HTTP 429 (`FreeUsageLimitError`):** Free-tier usage limit reached or restricted to the OpenCode client; use a paid model or subscribe to OpenCode Go.
