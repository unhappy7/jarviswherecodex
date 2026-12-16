> **EN** | [Русский](README.ru.md)

# Jarvis Proxy

A local OpenAI-compatible proxy in front of [jarvisai.to](https://jarvisai.to) with an API key pool,
key rotation and a web UI to manage keys.

**It only talks to jarvisai.to** and exposes one standard endpoint for any IDE or tool:
`http://127.0.0.1:8799/v1`.

## What it does

- **Hides the "Codex only" requirement.** jarvisai.to accepts only the OpenAI Responses API
  (`wire_api = responses`) with Codex headers. The proxy accepts plain Chat Completions
  (`/v1/chat/completions`) from any IDE, converts the request to Responses, adds the Codex headers
  and converts the SSE stream back to `chat.completion.chunk`. `/v1/responses` is relayed as-is.
- **Key pool.** Store any number of `sk-...` keys. Each request takes the least recently used key;
  a key that answers 401/402/403/429/5xx is put on cooldown and the next key is tried.
- **Web UI** at `/ui`: add/remove keys, enable/disable, clear cooldowns, watch pool stats and the
  request log.
- **Zero dependencies.** Pure Python standard library.

## Install

**What you need first:** an account on [jarvisai.to](https://jarvisai.to) and at least one API key
from its dashboard (`sk-...`). The proxy itself needs no account.

```bash
git clone https://github.com/unhappy7/jarviswherecodex
cd jarviswherecodex
python3 jarvis_proxy.py            # http://127.0.0.1:8799
```

Windows: use `python jarvis_proxy.py` (or `py -3 jarvis_proxy.py`).

Python 3.10+ is enough; nothing to `pip install`.

Options:

```bash
python3 jarvis_proxy.py --port 8799 --host 127.0.0.1 --db data/keys.sqlite3 --upstream https://jarvisai.to/v1
```

If the port is busy (`OSError: Address already in use`), pick another one, e.g. `--port 8800`,
and use that port in every URL below.

Keep it running in the background:

```bash
nohup python3 jarvis_proxy.py > proxy.log 2>&1 &
```

## Add keys

Open **http://127.0.0.1:8799/ui**, paste one or more `sk-...` keys (one per line) and press
**Add**. Keys are stored in `data/keys.sqlite3`. You can also add them without the UI:

```bash
curl -s http://127.0.0.1:8799/api/keys -H 'content-type: application/json' \
  -d '{"keys":["sk-your-key-1","sk-your-key-2"],"label":"main"}'
```

## Connect an IDE

Base URL: `http://127.0.0.1:8799/v1` · API key: anything (the real keys live in the pool) ·
Model: `gpt-6.1-sol` or `gpt-6-astra`.

### OpenCode (`opencode.json`)

```json
{
  "providers": {
    "jarvis": {
      "name": "Jarvis",
      "package": "@opencode/ai/providers/openai-compatible/responses",
      "settings": { "apiKey": "local", "baseURL": "http://127.0.0.1:8799/v1" },
      "models": {
        "gpt-6.1-sol": { "name": "GPT-6.1 Sol" },
        "gpt-6-astra": { "name": "GPT-6 Astra" }
      }
    }
  }
}
```

### Cline / Roo Code (VS Code)

Settings -> API Provider: **OpenAI Compatible** -> Base URL `http://127.0.0.1:8799/v1`,
API Key `local`, Model ID `gpt-6.1-sol`.

### Continue.dev (`~/.continue/config.yaml`)

```yaml
models:
  - name: Jarvis Sol
    provider: openai
    model: gpt-6.1-sol
    apiBase: http://127.0.0.1:8799/v1
    apiKey: local
```

### Cursor

Settings -> Models -> OpenAI API: Base URL `http://127.0.0.1:8799/v1`, key `local`,
add model `gpt-6.1-sol`.

### Zed (`settings.json`)

```json
{
  "language_models": {
    "openai": {
      "api_url": "http://127.0.0.1:8799/v1",
      "available_models": [{ "name": "gpt-6.1-sol", "max_tokens": 128000 }]
    }
  }
}
```

### OpenAI SDK

```python
from openai import OpenAI
c = OpenAI(base_url="http://127.0.0.1:8799/v1", api_key="local")
print(c.chat.completions.create(
    model="gpt-6.1-sol",
    messages=[{"role": "user", "content": "hello"}],
).choices[0].message.content)
```

### curl

```bash
curl -s http://127.0.0.1:8799/v1/chat/completions \
  -H 'content-type: application/json' \
  -d '{"model":"gpt-6.1-sol","messages":[{"role":"user","content":"hello"}]}'
```

## How to use it

1. Start `python3 jarvis_proxy.py`.
2. Add at least one key in the UI.
3. Point your IDE at `http://127.0.0.1:8799/v1` with any model from `GET /v1/models`.
4. Watch the **Log** section in the UI when something fails: status per request tells you
   whether the key is rate limited (429), dead (401) or the upstream is down (5xx).

Common errors:

| HTTP | Meaning | Fix |
|---|---|---|
| 401 | key invalidated | remove the key, add a fresh one |
| 402/403 | no quota or access denied | wait for quota reset or add another key |
| 429 | rate limited (per key/IP) | the proxy rotates automatically; more keys = more throughput |
| 503 | pool empty / all keys cooling | add keys or wait for cooldown |
| 400 `stream_required` | client sent `stream:false` to `/v1/responses` | use `/v1/chat/completions` or `stream:true` |

## API reference

| Method | Path | Description |
|---|---|---|
| GET | `/health` | liveness + pool stats |
| GET | `/v1/models` | models from upstream |
| POST | `/v1/chat/completions` | Chat Completions (converted to Responses) |
| POST | `/v1/responses` | Responses API (relayed as-is) |
| GET | `/api/stats` | pool stats |
| GET | `/api/keys` | keys (masked) |
| POST | `/api/keys` | `{"keys": [...], "label": ""}` |
| POST | `/api/keys/{id}/toggle` | enable/disable a key |
| POST | `/api/keys/{id}/clear-cooldown` | reset cooldown |
| POST | `/api/keys/{id}/delete` | delete a key |
| GET | `/api/logs` | recent requests |

## Notes

- The proxy is meant to run on `127.0.0.1`. Do not expose the port to the internet: anyone who
  reaches the UI can read your keys.
- Use it in line with the jarvisai.to terms of service; the keys are yours.
