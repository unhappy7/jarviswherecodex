[**EN**](README.md) | **Русский**

# Jarvis Proxy

Локальный OpenAI-совместимый прокси перед [jarvisai.to](https://jarvisai.to) с пулом ключей,
ротацией ключей и веб-мордой для управления ими.

**Он ходит только в jarvisai.to** и отдаёт один стандартный эндпоинт для любой IDE или тула:
`http://127.0.0.1:8799/v1`.

## Что умеет

- **Прячет требование «только Codex».** jarvisai.to принимает только OpenAI Responses API
  (`wire_api = responses`) с Codex-заголовками. Прокси принимает обычный Chat Completions
  (`/v1/chat/completions`) от любой IDE, конвертирует запрос в Responses, добавляет Codex-заголовки
  и конвертирует SSE обратно в `chat.completion.chunk`. `/v1/responses` пробрасывается как есть.
- **Пул ключей.** Любое число ключей `sk-...`. Каждый запрос берёт самый давно неиспользованный
  ключ; если ключ ответил 401/402/403/429/5xx, он уходит в кулдаун, а запрос пробует следующий.
- **Веб-морда** `/ui`: добавить/удалить ключи, вкл/выкл, сбросить кулдаун, статистика пула и лог.
- **Без зависимостей.** Только стандартная библиотека Python.

## Установка

**Что нужно заранее:** аккаунт на [jarvisai.to](https://jarvisai.to) и хотя бы один API-ключ из его
панели (`sk-...`). Самому прокси аккаунт не нужен.

```bash
git clone https://github.com/unhappy7/jarviswherecodex
cd jarviswherecodex
python3 jarvis_proxy.py            # http://127.0.0.1:8799
```

Windows: `python jarvis_proxy.py` (или `py -3 jarvis_proxy.py`).

Достаточно Python 3.10+; `pip install` не нужен.

Опции:

```bash
python3 jarvis_proxy.py --port 8799 --host 127.0.0.1 --db data/keys.sqlite3 --upstream https://jarvisai.to/v1
```

Если порт занят (`OSError: Address already in use`), возьми другой, например `--port 8800`,
и используй его во всех URL ниже.

Держать в фоне:

```bash
nohup python3 jarvis_proxy.py > proxy.log 2>&1 &
```

## Добавить ключи

Открой **http://127.0.0.1:8799/ui**, вставь один или несколько ключей `sk-...` (по одному на строку)
и нажми **Add**. Ключи хранятся в `data/keys.sqlite3`. Без морды:

```bash
curl -s http://127.0.0.1:8799/api/keys -H 'content-type: application/json' \
  -d '{"keys":["sk-твой-ключ-1","sk-твой-ключ-2"],"label":"main"}'
```

## Подключение IDE

Base URL: `http://127.0.0.1:8799/v1` · API key: любой (настоящие ключи живут в пуле) ·
Модель: `gpt-6.1-sol` или `gpt-6-astra`.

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

Настройки → API Provider: **OpenAI Compatible** → Base URL `http://127.0.0.1:8799/v1`,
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

Settings → Models → OpenAI API: Base URL `http://127.0.0.1:8799/v1`, ключ `local`,
добавить модель `gpt-6.1-sol`.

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
    messages=[{"role": "user", "content": "привет"}],
).choices[0].message.content)
```

### curl

```bash
curl -s http://127.0.0.1:8799/v1/chat/completions \
  -H 'content-type: application/json' \
  -d '{"model":"gpt-6.1-sol","messages":[{"role":"user","content":"привет"}]}'
```

## Как с ним работать

1. Запусти `python3 jarvis_proxy.py`.
2. Добавь хотя бы один ключ в морде.
3. В IDE укажи `http://127.0.0.1:8799/v1` и любую модель из `GET /v1/models`.
4. Если что-то падает, смотри секцию **Log** в морде: статус по каждому запросу сразу показывает,
   ключ упёрся в лимит (429), мёртв (401) или лёг upstream (5xx).

Частые ошибки:

| HTTP | Значение | Что делать |
|---|---|---|
| 401 | ключ невалиден | удали ключ, добавь свежий |
| 402/403 | нет квоты или доступ запрещён | жди сброса квоты или добавь другой ключ |
| 429 | лимит (на ключ/IP) | прокси сам ротирует; больше ключей = больше пропускная способность |
| 503 | пул пуст / все ключи в кулдауне | добавь ключи или подожди кулдаун |
| 400 `stream_required` | клиент послал `stream:false` в `/v1/responses` | используй `/v1/chat/completions` или `stream:true` |

## Справочник API

| Метод | Путь | Описание |
|---|---|---|
| GET | `/health` | живость + статистика пула |
| GET | `/v1/models` | модели из upstream |
| POST | `/v1/chat/completions` | Chat Completions (конвертируется в Responses) |
| POST | `/v1/responses` | Responses API (пробрасывается как есть) |
| GET | `/api/stats` | статистика пула |
| GET | `/api/keys` | ключи (замаскированные) |
| POST | `/api/keys` | `{"keys": [...], "label": ""}` |
| POST | `/api/keys/{id}/toggle` | вкл/выкл ключ |
| POST | `/api/keys/{id}/clear-cooldown` | сбросить кулдаун |
| POST | `/api/keys/{id}/delete` | удалить ключ |
| GET | `/api/logs` | последние запросы |

## Заметки

- Прокси рассчитан на `127.0.0.1`. Не выставляй порт в интернет: кто достучится до морды, увидит ключи.
- Используй в рамках ToS jarvisai.to; ключи твои.
