# Setup and deployment

Part of the PlanZ backend docs; start from the [README](../README.md).

## Quick start

Requirements: Python 3.11+, an OpenAI API key (or a local model, see below), and a MySQL or MariaDB database.

Create a `.env` file:

```
OPENAI_API_KEY=...
PLANZ_HOST=...
PLANZ_PORT=...
PLANZ_USER=...
PLANZ_PASSWORD=...
PLANZ_DATABASE=...
```

Run locally (serves on port 8000, set in `utils/config.yml`):

```bash
pip install -r requirements.txt
python app.py
```

### Local models

Every chat model and embedding is built in `modules/services/llm.py`, so any OpenAI-compatible server can stand in for OpenAI. With [Ollama](https://ollama.com) (`gemma4:12b` needs about 8 GB of disk and 10 GB of RAM while loaded):

```bash
ollama pull gemma4:12b
ollama pull bge-m3
export PLANZ_LLM_BASE_URL=http://localhost:11434/v1
export PLANZ_LLM_MODEL=gemma4:12b
export PLANZ_LLM_REASONING_EFFORT=none
```

| Variable | What it does |
|---|---|
| `PLANZ_CHAT_MODEL` | Model for `/chat`; default `gpt-6-luna` (79% right on 250 realistic chat messages against 52% for `gpt-4o-mini`, which shuts down on 2027-01-14). On gpt-6 models `reasoning_effort` is always sent as `none`: chat completions refuses structured output with reasoning on. |
| `PLANZ_PLAN_MODEL` | Model for the trial planning agents (suggester, planner, budget categorizer, dependency detector, description generator); default `gpt-6-luna`. On the 6 plan-quality cases it read every budget right and passed all 5 live checks, at about $0.0007 per plan. |
| `PLANZ_MODEL` | Model for the command bar's LLM fallback; default `gpt-6-luna` (11 of 12 updates the rules miss, against 3 for `gpt-4o-mini`; `evals/command_bar_eval.py`). |
| `PLANZ_LLM_MODEL` | Replaces every agent's model name. |
| `PLANZ_LLM_MODEL_FAST`, `_SQL`, `_MAIN` | A model for one role; unset roles use `PLANZ_LLM_MODEL`. `fast`: routing and extraction (chat classify, pick a tool, pick tables, command bar). `sql`: writing SQL when no fixed query fits. `main`: planning and Vietnamese writing (the default). |
| `PLANZ_EMBED_MODEL` | Embedding model; default `bge-m3` on a local server, `text-embedding-3-large` on OpenAI. `PLANZ_EMBED_BASE_URL=openai` keeps OpenAI embeddings. |
| `PLANZ_LLM_TIMEOUT` | Seconds before one call gives up; default 120 (OpenAI's own default is 600). |
| `PLANZ_LLM_MAX_RETRIES` | Retries per call; default 1 (OpenAI's default is 2, so one call could take 3 x the timeout). |
| `PLANZ_LLM_REASONING_EFFORT` | Sent as `reasoning_effort`. `none` turns thinking off; thinking models (qwen3.5) can otherwise generate for hours under a JSON schema. |
| `PLANZ_LLM_STRUCTURED_METHOD` | `json_schema` (default on a local server), `function_calling` or `json_mode`. Many local models write tool calls as plain text. |
| `PLANZ_LLM_API_KEY` | Only if the server checks one. |

`GET /healthcheck` shows the provider and the model for each role.

OpenAI models do not all take the same parameters, so `llm.py` adjusts them per model: `gpt-4o`/`gpt-4.1` get no `reasoning_effort`; `gpt-5-mini`/`-nano` get temperature 1 and effort `minimal`; `gpt-5.x` get your temperature and effort `none`; o-series get temperature 1 and effort `low`.

**Local fallback.** With a fallback set, OpenAI stays the main model and a local one takes over when OpenAI cannot answer:

```bash
export PLANZ_LLM_FALLBACK_BASE_URL=http://localhost:11434/v1
export PLANZ_LLM_FALLBACK_MODEL=gemma4:12b
export PLANZ_EMBED_FALLBACK_MODEL=bge-m3
```

- A bad key, a missing model or no credit left (401, 403, 404, 429 `insufficient_quota`) switches every call to the fallback for `PLANZ_LLM_FALLBACK_MINUTES` (default 30), then OpenAI is tried again.
- A timeout, a lost connection, a 5xx or a rate limit uses the fallback for that one call only.
- A 400 is a bug in our request and is raised, not hidden.
- Embeddings pick their provider on the first call and keep it, since vectors from two models cannot be compared.
- The log and `/healthcheck` (`fallback.active`, `fallback.reason`) say when and why the fallback is on; the reason holds only the error class and code, never the message (it can contain part of the key).

When a model call still fails, the API answers with a plain JSON error instead of a 500: `{"error": "model_timeout"}` (504), `model_unreachable` (503), `model_busy` (429) or `model_unavailable` (503). Model routes are plain `def`, so a slow model call runs in FastAPI's thread pool and does not freeze other requests.

With Docker Compose, the `local-llm` profile adds an Ollama container and pulls the fallback models once (see the comments in `docker-compose.yml`; Docker on macOS has no GPU, so on a Mac run the Ollama app and point the fallback at `http://host.docker.internal:11434/v1`):

```bash
PLANZ_LLM_FALLBACK_BASE_URL=http://ollama:11434/v1 docker compose --profile local-llm up -d
```

Model choice, measured on the chat gold set (`tests/sql_gold.json`: 42 questions, each asked in English and Vietnamese, 84 runs; M3 Pro, 18 GB, December 2026):

| Model | Basic (44) | Hard, a fixed query fits (22) | Hard, text-to-SQL only (18) | Total |
|---|---|---|---|---|
| `gemma4:12b` | 44 | 20 | 9 | **73 / 84** |
| `qwen3.5:9b` | 44 | 21 | 4 | 69 / 84 |
| `qwen2.5-coder:7b` | 44 | 20 | 3 | 67 / 84 |

Embeddings were scored by how often a Vietnamese question picks the same three few-shot examples as its English twin: `bge-m3` 73%, `qwen3-embedding:0.6b` 62%, `nomic-embed-text` 6%; on OpenAI `text-embedding-3-large` 63%, `text-embedding-ada-002` 55%, `text-embedding-3-small` 50%. One model for every role is enough for now; the role variables are there for when a stronger SQL model appears. The text-to-SQL column has only 9 questions and one run per model, so treat differences of one or two as noise. The writing (`main`) role is not measured yet.

Or with Docker:

```bash
docker build -t event-planning-multi-agents .
docker run --env-file .env -p 8000:8000 event-planning-multi-agents
```

On a server, `docker-compose.yml` reads `.env` next to it. Besides the database and OpenAI settings it needs:

```bash
PLANZ_IMAGE_TAG=2026-12-08                 # the image to run: a version or a git sha, never latest
PLANZ_AUTH_MODE=enforce                    # or warn for the first deploy, while the backend adds its header
PLANZ_API_KEYS=backend:<key>               # python -m modules.services.auth --new-key
PLANZ_CORS_ORIGINS=https://app.example     # only if browsers call this service themselves
PLANZ_AUTH_SECRET=<secret>                 # only if browsers call this service themselves (--new-key)
```

Then `docker compose up -d`, and `curl http://localhost:9000/healthcheck` shows `auth.mode`, the key names and `db_session`. Compose stops with a message when `PLANZ_IMAGE_TAG` or `PLANZ_AUTH_MODE` is missing, so a server cannot come up open because a line was forgotten.

The image installs `requirements-lock.txt`, the versions CI tests. `docker-compose.yml` needs `PLANZ_IMAGE_TAG` (a version or a git sha, never `latest`) and stops with a message when it is missing; its health check is a Python one-liner, since the slim image has no `curl`. The SQL agent's log (`sql_agent.log`) is written to `PLANZ_LOG_DIR`: `/app/logs` in the image, which compose mounts from `./app-logs`; `stdout` prints it instead; unset, it stays in the working directory. If the directory cannot be written (a mounted folder owned by another user), the log goes to stdout and the reason is logged.

`GET /healthcheck` confirms the service is up and lists each router, the auth mode (never a key or the secret) and the state of each few-shot example index. It needs no key, so the reason a router did not load is shown without the database's address, user and name; the log has the full text. Routers load one by one, so if MySQL is unavailable the template planner (`/templates`, `/dates/*`, `/events`) still serves, and the health check reports `DEGRADED` with the reason for each router that did not load.

Start-up calls no model. The few-shot example indexes (FAISS) are built on first use, not at import: before, importing the agents made about seven embedding calls, and a missing key or a dead network took a router down or hung the start. If an index cannot be built, or a question cannot be embedded, the prompt goes out without examples, the reason is logged and shown under `examples` in `/healthcheck`, and the build is tried again five minutes later. Embedding calls give up after `PLANZ_EMBED_TIMEOUT` seconds (default `30`) with `PLANZ_LLM_MAX_RETRIES` retries.

Plans and `/try` details are saved per `conversation_id` in SQLite, so they survive a restart. With a token the key is `u<user>:<conversation_id>` (or `w<workspace>:...` for a token without a user; `auth.owner_key`), so a conversation id sent with someone else's token opens an empty conversation, not theirs. The file is `app-data/state.sqlite` unless `PLANZ_STATE_DB` points elsewhere; with Docker, mount `app-data` as a volume (as in `docker-compose.yml`). If SQLite cannot open, the service logs an error and falls back to memory.

### Access control and limits

All of this is set by environment variables and read by `modules/services/auth.py` and `modules/services/limits.py`. With nothing set the API behaves as before, except for the size, rate and time limits, which have defaults.

| Variable | Default | What it does |
| --- | --- | --- |
| `PLANZ_AUTH_MODE` | `off` | `off`: no check. `warn`: every missing or wrong key or token is logged and counted and the request goes through (use it to see what `enforce` would refuse: `auth.since_start` in `/healthcheck`). `enforce`: 401 for a missing or wrong key or token, 403 for a token of another project, user or workspace, or one without the scope a route needs. Any other value counts as `enforce`. `docker-compose.yml` has no default: it stops until `.env` names one. |
| `PLANZ_API_KEYS` | unset | Keys of the servers that may call, `name:key,name:key` (for example `backend:<key>`), 32+ random characters each (`python -m modules.services.auth --new-key`). Sent as `X-API-Key`. The name is what the log and `/healthcheck` show; the key is never shown. |
| `PLANZ_AUTH_SECRET` | unset | Secret that signs user tokens, 32+ random characters (`--new-key`). Needed only when browsers call this service themselves. With `enforce` and neither a usable key nor a usable secret, protected routes answer 503. |
| `PLANZ_AUTH_SECRET_PREVIOUS` | unset | The secret used before the last rotation; tokens signed with it are still accepted. Remove it once the longest token life has passed. |
| `PLANZ_AUTH_AUDIENCE` | `planz-ai` | The `aud` a token must carry, so a token the backend signed for another service is not accepted here. |
| `PLANZ_AUTH_ISSUER` | unset | When set, the `iss` a token must carry. |
| `PLANZ_AUTH_MAX_TTL_S` | `3600` | Longest life of a token (`exp - iat`) in seconds; a longer one is refused. |
| `PLANZ_CORS_ORIGINS` | unset (any origin) | Comma-separated origins a browser may call from, e.g. `https://app.planz.vn,http://localhost:3000`. |
| `PLANZ_MAX_MESSAGE_CHARS` | `4000` | Longest chat message, `/try` brief, command or question. Read at start-up. |
| `PLANZ_MAX_PAYLOAD_CHARS` | `20000` | Longest JSON document sent as text (`/schedule`, `/description`, `/dependency`, `/budget_category`). Read at start-up. |
| `PLANZ_MAX_DESCRIPTION_TASKS` | `60` | Most tasks one `/description` request may ask steps for (each is one model call). |
| `PLANZ_RATE_LIMIT_PER_MIN` | `60` | Requests per caller per minute on the routes that call a model (`/chat`, `/report`, `/chat/feedback`, the planner routes, `/events/{id}/ask`, `/events/{id}/commands`). `0` turns it off. |
| `PLANZ_SERVICE_RATE_LIMIT_PER_MIN` | `600` | The same limit for a server caller (`X-API-Key`) on a request that names no end user. `0` turns it off. |
| `PLANZ_REQUEST_TIMEOUT_S` | `300` | Seconds before a request is answered 504. `0` turns it off. |
| `PLANZ_DB_READ_ONLY` | `on` | Every connection to the PlanZ database is set to read-only transactions (`SET SESSION TRANSACTION READ ONLY`), so MySQL itself refuses a write. `off` skips it. |
| `PLANZ_SQL_TIMEOUT_S` | `15` | Seconds one SELECT may run on the PlanZ database (`MAX_EXECUTION_TIME`, or `max_statement_time` on MariaDB). `0` = no limit. |
| `PLANZ_CHAT_HISTORY_DAYS` | `90` | Chat turns older than this are deleted, once a day. `0` keeps them for ever. |
| `PLANZ_CHAT_OPTIONS` | `1` | `0`: the chat never returns `options` and asks back in words only (see "Options in chat answers"). |

**How sign-in works.** This service keeps no users and sees no password; the PlanZ backend is the only place that knows who is signed in and what they may open. There are two ways in ("Calling the API" below shows both with requests). (1) **Server to server:** the backend calls from its own server with `X-API-Key`. Whoever holds the key is the backend, so the project and user it names are taken as checked, and the key never reaches a browser. (2) **Browser to this service:** the backend trades its key for a token for one user in one project (`POST /auth/token`), valid for minutes, and gives it to the browser, which sends `Authorization: Bearer <token>`. The ids in the request must then equal the ids in the token, and what is stored (chat history, planner state, traces) is filed under the token's ids, never under an id the client chose.

The token is a standard JWT signed with HS256. `POST /auth/token` makes it; a backend that prefers to sign its own can, with any JWT library and `PLANZ_AUTH_SECRET`.

| Claim | Required | Meaning |
| --- | --- | --- |
| `aud` | yes | `planz-ai` (`PLANZ_AUTH_AUDIENCE`); a text or a list that contains it. |
| `iat`, `exp` | yes | Issued at and expiry, unix seconds. `exp - iat` may not exceed `PLANZ_AUTH_MAX_TTL_S`; 30 seconds of clock difference are allowed. |
| `project_id`, `user_id` | for `/chat`, `/report`, `/chat/feedback` | Must equal the ids in the request body. |
| `workspace_id` | for the template planner | Must equal the workspace of the event (`/events`, `/workspaces/{id}/events`, share-link management). |
| `scope` | for operator routes | Words separated by spaces. `admin` opens `/traces/*` and `/reminders/run` (which also need their own switch). |
| `iss` | when `PLANZ_AUTH_ISSUER` is set | Must equal it. |
| `nbf`, `jti` | no | `nbf` is honoured; `jti` (an id of the token) is written to the log line of every accepted request. |

A claim the token does not carry grants nothing. The planner routes (`/try`, `/schedule`, `/description`, `/dependency`, `/budget_category`) and the routes that read no stored data (`/templates`, `/dates/*`, `/budget/check`) need any valid token; `/try` and `/schedule` keep their state under the token's user (see below). Open without a token: `/healthcheck` and the guest pages `/s/{token}`, where the link is the credential. `/traces/*` and `/reminders/run` show or touch every project's data: they stay behind their own switches (`PLANZ_TRACE_ADMIN`, `PLANZ_JOBS_API`), and with auth on they also need a token with scope `admin`: neither a user's token nor the backend's key opens them. With auth `off` the switch is their only guard, and `/healthcheck` says so.

What the backend has to do for way 2: (1) ask for a token after its own check that this user may open this project (default life 15 minutes); (2) hand it to the browser with the page and again when the browser gets a 401; (3) keep its API key on the server, never in front-end code. An operator's job that calls `/reminders/run` signs a fresh `admin` token per run (below).

```bash
python -m modules.services.auth --new-key                                                    # a key or a secret
python -m modules.services.auth --project-id 7 --user-id 3 --workspace-id default --ttl 600   # a user's token
python -m modules.services.auth --scope admin --ttl 300                                       # an operator's token
python -m modules.services.auth --verify <token>      # check a token the backend signed, and see what it grants
```

The last three read `PLANZ_AUTH_SECRET` (and the other settings) from the environment or `.env`.

**Turning it on.** (1) Put `PLANZ_API_KEYS=backend:<key>` and `PLANZ_AUTH_MODE=warn` in `.env` and deploy; nothing is refused. (2) The backend adds the `X-API-Key` header. Read `auth.since_start` in `/healthcheck`: `refused` lists what `enforce` would have refused, by kind (`missing_token`, `invalid_key`, `invalid_token`, `wrong_scope`, `no_secret`); the log has one line per case with the route and the reason. (3) When `refused` stays empty, set `PLANZ_AUTH_MODE=enforce`. If the backend adds the header before the deploy, go straight to `enforce`. With user tokens, planner conversations started without one start over once, because their state moves under the token's user.

**Changing a key or the secret.** A key: add the new one under a second name (`backend:<old>,backend2:<new>`), restart, switch the backend, then remove the old entry. The token secret: set `PLANZ_AUTH_SECRET_PREVIOUS` to the current secret and `PLANZ_AUTH_SECRET` to the new one, restart; both are accepted, and the previous one can go after `PLANZ_AUTH_MAX_TTL_S` seconds. After a leak, remove the old value at once: everything signed or sent with it stops working.

**Not built, on purpose.** A key speaks for the whole backend: it can name any project and user, so it must stay on the server, and it is the backend's own permission check that keeps users apart on way 1. The token secret is shared between whoever signs and this service: fine while this service signs its own tokens; with a second signer, move to an asymmetric key (RS256 or EdDSA with a JWKS address). A single token cannot be withdrawn before it expires (no list of used or revoked `jti`), which is why lives are short. The service does not ask the database whether a user is a member of a project: the backend decided that before it called. Network limits (who can reach the port at all) and HTTPS belong to the deployment.


**Limits.** A request that is too long gets 422 (or 413 for `/try` and for too many `/description` tasks) with the limit in the message; a caller over the rate limit gets 429 with `Retry-After`. The caller is the user of a verified token, else the `user_id` in the body, else the client address. The count lives in the process's memory, which fits the single worker the app runs with; several workers would each count on their own. The deadline bounds how long a caller waits, not how long the server works: a handler runs on a worker thread that cannot be stopped from outside, so after the 504 the work goes on until its own model timeouts (`PLANZ_LLM_TIMEOUT`) end it and its answer is dropped. `/report` accepts only digits as `project_id`, because the weekly report puts the id into its SQL text.

**Who is asking.** `/chat` takes `project_id` and `user_id` from the request body. With `PLANZ_AUTH_MODE=off` nothing proves them: anyone who can reach the API can name any project and read it. The checks on SQL keep a chat inside the project it was opened for; only the signed token says the caller may open that project. Run `warn` first (the log shows what `enforce` would refuse), then `enforce`.

**Database user and session.** Three layers keep the chat from changing data or reading another project: (1) `PLANZ_USER` should be a MySQL user with `SELECT` only on the `planz_*` tables, since the app never writes to that database; (2) every connection is opened read-only with a time limit (`utils/db_engine.py`); a setting the server refuses is logged as an error and shown under `db_session` in `/healthcheck`, and the connection is still used; (3) the checks and the rewrite of model-written SQL (see Reliability rules). The session settings are covered by unit tests with a stand-in connection and have not yet been run against a MySQL server. The connection pool tests a connection before using it and replaces connections older than `PLANZ_DB_POOL_RECYCLE_S` seconds (default `1800`), so a connection MySQL closed overnight does not fail the first chat of the morning.
