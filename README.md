# Lagoa

A self-hosted, multi-user API for chatting with AI models, cloud and local. Lagoa keeps every user's chats,
remembers long conversations without sending all of them to the model, and makes sure nobody burns through
your tokens.

**Stack:** Python 3.14, FastAPI, SQLAlchemy 2 (async) + asyncpg, PostgreSQL 17, Alembic, Pydantic 2, PyJWT,
Argon2, pytest, uv, Docker Compose.

## Features

- **Several providers behind one interface:** Groq, Google Gemini, Anthropic Claude and local models through
  Ollama. A user picks the model for each question.
- **Long-term memory:** recent messages go to the model word for word, older ones as a running summary.
- **Limits:** messages per minute and per day, a daily token budget for each user and for the whole service,
  one answer at a time, and limits on sign-ups and sign-ins.
- **A stop that really stops:** closing the connection cancels the request to the model.
- **Small touches by a helper model:** chat titles and quick replies.
- **Accounts:** sign-up and sign-in with a JWT access token.

## Quick start

You only need Docker.

1. Create `.env` from the example:

   ```bash
   cp .env.example .env
   ```

2. Fill it in:
   - `JWT_SECRET`, at least 32 characters:
     `python -c "import secrets; print(secrets.token_urlsafe(48))"`;
   - `POSTGRES_PASSWORD`;
   - at least one key, `GROQ_API_KEY` or `GEMINI_API_KEY`, or a running [Ollama](https://ollama.com/download)
     with `ollama pull qwen3.5:4b`.

3. Start:

   ```bash
   docker compose up --build
   ```

The API container applies the migrations and starts the server.

- Swagger UI: <http://localhost:8000/docs>. Register through `POST /api/auth/register`, then click
  **Authorize** and enter the same login and password.
- API: <http://localhost:8000/api>

The available models are checked at startup: after adding a key or pulling a model, run
`docker compose up -d --force-recreate api`.

### Example

```bash
API=http://localhost:8000/api

TOKEN=$(curl -s $API/auth/register -H "Content-Type: application/json" \
  -d '{"login": "max", "password": "correct-horse"}' | jq -r .access_token)

curl -s -X POST $API/chats -H "Authorization: Bearer $TOKEN"

curl -s $API/chats/1/messages -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"prompt": "Hi! Who are you?"}'
```

```json
{
  "answer": "Hi! I'm an AI assistant...",
  "model": "qwen/qwen3.8-27b",
  "chat": {
    "id": 1,
    "title": "Meeting the assistant",
    "created_at": "2026-12-27T12:00:00Z",
    "updated_at": "2026-12-27T12:00:05Z"
  }
}
```

## API

| Method | Path | Description |
|---|---|---|
| POST | `/api/auth/register` | Sign up (JSON); returns an access token |
| POST | `/api/auth/login` | Sign in (form with `username` and `password`); returns an access token |
| GET | `/api/auth/me` | The signed-in user |
| GET | `/api/chats` | The user's chats, most recently active first; `limit`, `offset` |
| POST | `/api/chats` | Create an empty chat |
| PATCH | `/api/chats/{id}` | Rename a chat |
| DELETE | `/api/chats/{id}` | Delete a chat with its messages |
| GET | `/api/chats/{id}/messages` | Messages of a chat; `limit`, `before` for older ones |
| POST | `/api/chats/{id}/messages` | Ask a question; returns the answer |
| GET | `/api/chats/{id}/suggestions` | Quick replies to the last answer |
| GET | `/api/models` | Available models and the default one |
| GET | `/api/usage` | What the user has used of the day's limits |
| GET | `/api/health` | 200 when the server and the database work |

Everything except sign-up, sign-in, `/api/models` and `/api/health` needs an `Authorization: Bearer <token>`
header.

Every error has the same body, `{"detail": "...", "code": "..."}`. `detail` is for people, `code` for
programs:

| Status | `code` |
|---|---|
| 400 | `unknown_model` |
| 401 | `not_authenticated`, `invalid_credentials` |
| 404 | `chat_not_found` |
| 409 | `login_taken` |
| 413 | `content_too_large` (a body over 1 MB) |
| 422 | `invalid_request` (with a list of `errors`), `model_refused` |
| 429 | `too_many_requests`, `too_many_attempts`, `token_budget_exceeded`, `answer_in_progress` |
| 502 | `empty_answer` |
| 503 | `model_unavailable`, `model_quota_exceeded`, `service_budget_exceeded`, `no_models` |

## Limits

Every limit is a variable in `.env`; the defaults are in [.env.example](.env.example).

| Limit | Default | Why |
|---|---|---|
| Messages per user | 10 a minute, 200 a day | No loops |
| Tokens per user | 100,000 a day | One user cannot spend everyone's share |
| Tokens of the whole service | 1,000,000 a day | The most a day can cost you, whatever happens |
| Answers at once per user | 1 | Parallel requests cannot slip past the budget |
| Quick replies per user | 20 a minute | They call a model too |
| Sign-ups per address | 5 accounts a day, 10 attempts an hour | New accounts would multiply the limits |
| Sign-ins per address | 10 failures per login, 100 attempts in total, in 15 minutes | Password guessing |

- "A day" is 24 hours from the first use, not a calendar day.
- Tokens are the numbers the providers report, for the question, the answer and the helper tasks together.
  Local models are free: they do not count and work even when the budget is spent.
- An estimate is reserved before a model is asked and settled afterwards, so parallel requests cannot spend the
  same last tokens. Only the answer that uses up the budget may go over it.
- Stopping an answer does not make it free: the question and roughly what was written by then are charged, but
  never more than the longest answer (`MAX_ANSWER_TOKENS`).
- A refusal is 429 (or 503 for the budget of the service) with a `Retry-After` header.
- The counters live in PostgreSQL and change atomically, so they survive a restart and hold for several
  server processes.

**Behind a reverse proxy** set `FORWARDED_ALLOW_IPS` to the proxy's address as the API sees it (with Docker
Compose and a proxy on the host, `172.16.0.0/12`). Otherwise all users share the proxy's address, and its
sign-in limits.

## Models

A cloud model is available when the key of its provider is set, a local one when it is pulled into a running
Ollama. Which models are offered is set by `CHAT_MODELS` and `DEFAULT_MODEL`.

`HELPER_MODELS` sets who works for the app rather than for the user: `title` names new chats, `quick_replies`
suggests short answers, `summary` keeps the memory. `null` gives the work to the chat's own model. If a helper
model is not available, `"fallback": "chat"` gives its work to the chat's model; without it the work is skipped.
By default titles and quick replies are made by a small local model, so that they cost nothing.

Free tiers have limits of their own. Groq, for one, limits the tokens of a minute; if it refuses long
conversations (`model_quota_exceeded`), lower `MAX_ANSWER_TOKENS` and `MAX_CONTEXT_CHARS`.

To add a provider, write a subclass of `AIClient` ([client.py](app/infrastructure/ai/client.py)) with one
method, `_complete`, and add it to `_create_client` in [registry.py](app/infrastructure/ai/registry.py).

## Memory

Models keep nothing between requests, so the conversation is sent with every question. To keep that small,
Lagoa splits it in two:

- **recent messages** are sent word for word: always the last `KEEP_LAST` (10), plus the older ones that are
  still waiting for the summary;
- **older messages** are folded into a summary, `SUMMARISE_EVERY` (10) at a time, after the answer was sent.

If the summary cannot be updated, its messages stay in the first part, and the next try comes ten minutes
later. When the first part grows over `MAX_CONTEXT_CHARS`, its older messages are shortened.

## Architecture

```
main.py                 application, lifespan: creates the services
app/
├── core/               settings, errors, database session, shared schemas
├── gateway/            one call to a model: request and answer types, budgets, timeout, stop
├── infrastructure/
│   └── ai/             clients of Groq, Gemini, Claude and Ollama, registry of the available models
└── modules/
    ├── auth/           accounts, passwords, access tokens
    ├── chats/          chats, answers, memory, titles, quick replies
    ├── limits/         request limits, token budgets, answer slots
    ├── models/         list of models
    └── health/
migrations/             Alembic
tests/
├── unit/               isolated checks of individual components
└── integration/        API, database, migrations and provider SDKs
```

Each module has the same layers, and each layer knows only the one below it:

```mermaid
flowchart LR
    client[Client] --> router["router<br/>HTTP, schemas"]
    router --> service["service<br/>rules, transactions"]
    service --> repository["repository<br/>queries"]
    service --> inference["InferenceService<br/>budgets, timeout, stop"]
    inference --> ai["AI clients"]
    service -->|titles, summaries,<br/>quick replies| ai
    repository --> pg[(PostgreSQL)]
    ai --> providers["Groq · Gemini<br/>Claude · Ollama"]
```

- Everything is asynchronous, from the endpoints to the database driver and the AI clients. No database
  connection is held while a model writes its answer.
- Services raise errors of `app/core/exceptions.py`, and one handler turns them into responses.
- A module uses another one through its service or dependency, not through its tables.

## Development

You need [uv](https://docs.astral.sh/uv/) and Docker.

```bash
uv sync
docker compose up -d db          # PostgreSQL on localhost:5433
uv run alembic upgrade head
uv run uvicorn main:app --reload
```

Checks, the same as in CI:

```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy
uv run pytest --cov              # fails below 100% of lines and branches
```

Run either group separately with `uv run pytest tests/unit` or `uv run pytest tests/integration`.
Unit tests need neither Docker nor PostgreSQL. Integration tests that need PostgreSQL start a
container or use a separate schema on the server specified by `TEST_DATABASE_URL`.
Neither group calls an AI provider. The coverage threshold applies to the full suite.

After changing a module's `models.py`, make a migration, read it and apply it:

```bash
uv run alembic revision --autogenerate -m "Describe the change"
uv run alembic upgrade head
```

## Limitations

- Access tokens live for 7 days (`ACCESS_TOKEN_MINUTES`) and cannot be revoked one by one; changing
  `JWT_SECRET` signs everyone out.
- An answer comes whole, not word by word.
- The summary keeps the gist of old messages, not their exact wording.
