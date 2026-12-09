# Event Planning Multi-Agents

**An AI backend that suggests events, builds schedules with budgets, and answers questions about stored events.**

An early public version of the AI backend of [PlanZ](https://www.planz.ai/en/), built by [Khang Tran](https://tmkhang1999.github.io) at Vitex Software with LangGraph and FastAPI.

<img src="assets/planz-agents.svg" width="100%" alt="Animated sketch of the three agents: the Event Suggester classifies a request and suggests options, the Event Planner checks the budget, writes the schedule and sums up the event, and the Event Database classifies a question, writes and runs SQL, and answers in words."/>

**Figure 1.** The three agents and the path each request takes.

## Overview

Event agencies make many small decisions about dates, tasks, budgets and suppliers, and they need fast, reliable answers. This repo splits that work across specialized agents behind one FastAPI service.

In production, PlanZ handled hundreds of requests a day. After adding LangSmith tracing, structured outputs and retries, agent failures fell from about 15% to about 5% (estimated from monitoring). The production system is not open source; this version is the early backend and uses MySQL or MariaDB.

## Agents and tools

| Component | What it does | Endpoint |
|---|---|---|
| Event Suggester | Classifies the request, extracts details (budget, guests, theme), and suggests what is missing | `/try` |
| Event Planner | Writes tasks for before, during and after the event, with a timeline and budget | `/schedule` |
| Event Database | Turns a question into SQL, runs it, and answers in plain words; asks back when the question is unclear | `/chat` |
| Template planner | Builds a plan from a reviewed event-type template, with absolute dates, sub-events and payment dates; no LLM | `/templates`, `/dates/parse`, `/events` |
| Command bar | Turns "da coc nha hang 10tr" into a change the user confirms, and answers questions about one event | `/events/{id}/commands`, `/events/{id}/ask` |
| Utility tools | Budget categories, task dependencies, task descriptions, weekly reports | `/budget_category`, `/dependency`, `/description`, `/report` |

## Example outputs

| Event Suggester | Event Planner | Event Database |
|---|---|---|
| <img src="assets/detail_suggestion.png" alt="Suggested event details"/> | <img src="assets/event_schedule.png" alt="Generated schedule with tasks and budgets"/> | <img src="assets/database.png" alt="Answer to a question about stored events"/> |

**Figure 2.** One output from each agent.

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
| `PLANZ_MODEL` | Model for the command bar's LLM fallback; default `gpt-6-luna` (11 of 12 updates the rules miss, against 3 for `gpt-4o-mini`; `tests/realistic/command_bar_eval.py`). |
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

## Reliability rules

The LLM drafts; plain code checks anything that involves numbers or state.

- **Amounts and durations** such as `15tr`, `1tr5`, `2.000.000d`, `800k`, `15-20tr`, `8 gio` and `1h30` are read by `utils/vn_parsing.py`. Totals are recomputed in code, and a cell that cannot be read is listed in `Notes` instead of failing the request.
- **Budget**: the user's budget is never replaced. The model may add an estimate as advice, and `/schedule` returns a `Budget check` (planned total, difference, `within_budget` / `over_budget`) computed in code. A range budget is checked against its upper bound, and a rate with a count (`1tr5 moi mam, 5 mam`, `200k per guest, 80 guests`) is multiplied out; a rate with no count is reported as unreadable so the user gives the total.
- **Schedule checks**: before the budget loop, code checks every generated schedule: empty tables, costs and efforts that are not numbers, deadlines that cannot be read or sit on the wrong side of the event, tasks already due (when the event date is known) and duplicate tasks. Code fixes what needs no judgement (exact duplicate rows, rows out of date order). The rest goes back to the model with the exact issues and the formats code can read, for up to `PLANZ_CHECK_ROUNDS` rounds (default 2, max 5); a round is kept only if it leaves fewer issues. Anything left is listed under `Schedule check` in the response. User edits are checked but not revised.
- **Far under budget**: a plan that uses less than `PLANZ_UNDER_BUDGET_SHARE` of the budget (default 0.3) usually has tasks left at 0, not a frugal plan (gemma4 once planned 1,150 USD of a 15,000 USD offsite). `Budget check` keeps `within_budget` and adds `warning: far_under_budget`, the share used and the number of unpriced tasks. The model then gets one round, with the exact room left and the unpriced tasks, to price them; code keeps the round only if it raises the total, stays within budget, lowers no line and keeps every row (`Budget fit` status `priced_after_revision`). On that offsite the round gave 7,950 USD.
- **Budget loop**: when a generated schedule is over budget, the model gets the exact overage and every costed line (largest first) and returns edits that may only lower or remove lines. Code applies them and re-totals; a round that does not lower the total is discarded. After `PLANZ_BUDGET_ROUNDS` rounds (default 2, max 5) a plan still over budget is left as is, and `Budget fit` lists the largest lines to consider cutting; nothing is cut automatically. Cuts of 70% or more on one line are flagged as possibly unrealistic. User edits are never revised.
- **Fixed queries first** (`/chat`): the model picks one of nine fixed queries in `chat_tools.py` (budget summary, budget per category, over budget, expenses, task counts, task lists, milestones, event info, members) and fills a few fields (status, person, category, milestone); code matches names against this project's data, binds every value as a parameter and runs SQL written by hand. Code also checks the model's fields: a field the question never mentions is dropped (a name must appear in the question; `late` needs a word such as "late", "tre" or "qua han"; a final "khong" is a question, not a negation). If the question needs something the chosen query cannot do (a milestone filter on tasks, a name the project does not have), text-to-SQL answers instead. Plain "Minh" is a name; only "minh" with its accent, "toi" or "me" mean the user asking. `PLANZ_CHAT_TOOLS=off` turns this off for comparisons.
- **SQL from the model** (`/chat`): when no fixed query fits, before a query reaches the database, code parses it with sqlglot and runs it only if it is one SELECT (CTEs allowed), reads only the configured `planz_*` tables, calls only functions on a list (date, text, number, aggregate and window functions; not `SLEEP`, `LOAD_FILE`, `VERSION`, `USER`, `REPEAT`, `UUID`, nor anything unknown), reads no server variable (`@@version`), reads at most 12 tables, uses `WITH` only at the start and never with a table's name or `RECURSIVE`, and filters on this chat's project id (and no other; a filter inside an `OR` does not count). A query that passes is then **rewritten before it runs**: every table it reads is replaced by a view of that table limited to this project (`SCOPE` in `sql_guard.py`), so the limit holds whatever the query's own WHERE says. Tasks, milestones, expenses, budgets and currency are limited by `project_id`, the project by its id, people to those on a task of this project (assignee or collaborator), roles to those people (and to the project when `planz_roles_in_project` has a `project_id` column), settings to a short list of display settings (`SAFE_SETTINGS`). The view of people shows only `SAFE_USER_COLUMNS` (id, names, job title, type, status), not password hashes or contact data, and any column named like a secret is hidden in every table. The schema text and sample rows the model gets when a query has to be fixed go through the same views. A table with no rule and no `project_id` column is closed: it is left out of the prompt and a query that reads it is refused (with the default config that closes `planz_clients` and `planz_project_status`, which no query used). The text sent to the database is generated from the parsed query, without comments, so what was checked is what runs. A `LIMIT 50` is added when the query has none and a larger or computed limit is cut to 200; when that limit cuts the list, code counts every matching row and the answer states the real total and that the first 50 are shown. A query that fails a check or the database goes back to the model with the exact reason, up to 3 times; then the user gets a plain error. When a query runs but returns 0 rows, code checks the names it filters on (`first_name`, `last_name`, `title`): if a name does not exist in this project, the model gets the closest real values for one more try ("Lan" -> "Lan Anh"). Only this project's values are looked up. The project id must be a positive integer, and the lookups for names and budget titles use bound parameters. Queries code writes itself (fixed queries, the query builder, grounding) always carried the project id as a bound parameter; their role lookups are now limited to this project's people too. `tests/test_sql_agent.py` keeps a list of ways to write around a project filter (`NOT`, `OR`, `UNION`, self-join, a subquery, an executable comment) and checks that none of them returns a row of another project.
- **What the message points to** (`/chat`, `event_database/grounding.py`): before the model decides, code looks up the words of the message in this event's own data and adds what it finds to the prompt: people by first name (two people who share one are both listed), titles of tasks, expenses, milestones and budget categories, dates ("tuan sau", "hom 18", a milestone used as a date) and amounts ("10tr" with the expenses of that amount). A match on one common word is shown as such ("only the word 'x' matches"), a one-letter word never matches, and a word typed with accents must match with the same accents. A name or an amount that several rows share is settled by the earlier turn when exactly one of them was its subject. The model still decides; it no longer has to recall 150 titles from a long list.
- **Checks after the decision** (`/chat`, `event_database/checks.py`): code compares what the model chose with what the message says, and the model gets one line per finding and decides again (at most two revisions of a spec, one of the action; it may keep its choice). Findings: small talk treated as a data question, a question back that the earlier turn already settles, a money question answered from the task list, a time in the message with no date filter, a clearly named item missing from the result, and a word with a fixed meaning whose field is empty (`FIELD_CUES`: "chua assign" = `missing`, "khong phai toi phu trach" = `not_assignee`, "bo ... ra" = not expressible, use SQL). A test keeps `FIELD_CUES` and `NO_CUE` equal to the spec's fields. Rules that fired on right answers in a dry run on the dev logs were dropped and are noted in the code. Counts and sums of a result are computed in code (`computed_by_code`) and the answer copies them.
- **Ask or answer** (`/chat`): when a message has more than one reading, code applies one rule, aiming for replies that are reliable, fast and comfortable. (1) The message or the earlier turn settles it (a follow-up that names nothing new, a name or an amount the turn before was about, a shared first name followed by words of one person's role such as "Linh ben nhan su" or "Linh agency"): answer, and the reply opens with the reading taken ("Minh hieu cau nay la: ...") so one message corrects it. (2) A few candidates and a short answer (a first name up to 3 people share with up to 10 rows together, an amount up to 4 expenses have): answer for each in one reply. (3) Otherwise: one short question that names the options, with the number of rows behind each name. A reading is never taken without being shown. Limits: `ASSUME_MAX_PEOPLE`, `ASSUME_MAX_ROWS` in `checks.py`. Two cases are settled by code before or after the model: a first message made only of words that name no topic (`grounding.vague`) is asked back with the event's parts as options, without a model call; and a count, total or breakdown that follows a turn about one part and names no part of its own opens with the reading taken and offers the other scope (`chat_action.other_scope`, `trace.other_scope`).
- **Answers are HTML, and only harmless HTML leaves** (`/chat`, `event_database/html_safe.py`): the answer is written by a model from stored text (task titles, notes) and the user's message, and either can carry markup. At the one exit of the chat the answer is parsed and written again from an allowlist: the tags the prompts ask for (`p`, `ul`, `li`, `a`, `strong`, `em`, `br`, tables, headings), on a link only its `href` and only `http`, `https`, `mailto`, `tel` or a relative address, and text escaped again. `script`, `style`, `iframe`, `svg`, forms and their content are dropped; so are images, because a browser fetches one without a click and its address could carry data out; any other tag is dropped and its text kept. What was removed is logged and returned as `markup_removed` in the answer's details. Of 4,228 distinct saved answers, 4,058 come out byte for byte the same and 170 differ only in how a quote is written; none changes its visible text. The front end should still treat the answer as untrusted.
- **Database errors** (`/chat`): when the database refuses a checked query, the model gets the driver's message to fix it (`db_error_for_model`), without the statement that ran (ours, with the project views) and without the database name; the full error is in the log.
- **Chat history**: `/chat` keeps the last 50 turns per project, user and `conversation_id` in the state DB (`chat_turns` table), so a restart keeps the conversation. The stored key is `p<project>:u<user>:<conversation_id>` (`auth.conversation_key`), built from the ids the token check accepted: a caller who sends another person's `conversation_id` gets an empty history, not theirs. Chat traces carry the same key as `subject_id`; the response still returns the `conversation_id` the client sent. Conversations stored before this key was introduced start over once. Turns older than `PLANZ_CHAT_HISTORY_DAYS` days (default 90) are deleted once a day. Follow-ups ("only the late ones") are rewritten into full questions using the last 5 turns, as short plain text; the first turn skips that model call.
- **Requests are bounded**: every text field has a maximum length, `/description` refuses more tasks than `PLANZ_MAX_DESCRIPTION_TASKS` before calling the model and runs at most 8 calls at a time, each caller has a per-minute budget, and a request that is not done after `PLANZ_REQUEST_TIMEOUT_S` is answered 504 (see "Access control and limits").
- **No model at start-up**: example indexes are built on the first request that needs them; a failure means a prompt without examples and a logged reason, not a router that did not load.
- **Edits** are typed `update`, `insert` or `delete` operations on numbered rows. `insert` at `-1` appends a task. The header and Total rows are protected. Editing a conversation with no saved plan returns HTTP 409.
- **Multi-turn intake**: `/try` merges each turn into the details from earlier turns of the same `conversation_id`.
- **Intake decided in code**: the `/try` form (a `Command` line plus one question per detail) is unchanged, and the response adds an `intake` block computed in code. It names the matching template (keywords in each template's `intake` block; the longest match wins), each detail's state (`filled`, `missing`, `unreadable` with the reason, or `ambiguous` with the solar and lunar options), the required details still missing in order (`next_slot`), `ready`, the template's assumptions and the budget floor check. Required details come from the template (wedding: date, guests, budget) or default to date and guests. Guest counts given as tables ("30 mam") are not converted, since a table seats 6 to 10 people depending on the region. Code also checks the model's form and puts back any value the user gave that the model changed.
- **Language**: the plan's language is decided in code (`detect_language` in `utils/vn_parsing.py`) from Vietnamese-only letters or common words, and stated to the model for the schedule and the summary. Without it, gemma4 wrote English plans for Vietnamese typed without accents (`dam cuoi`, `tat nien cong ty`). A place name alone (`wedding in Da Nang`) does not make a request Vietnamese; when there is no sign either way, the prompt's own "same language" rule applies. Edits are not told the language.
- **Tone**: funerals, death anniversaries (dam gio) and similar topics are detected in code, with or without diacritics, and get a calm, respectful prompt instead of the default witty one.
- **Dates**: `utils/lunar.py` converts between solar and Vietnamese lunar dates (UTC+7, leap months included) with no extra package. `/schedule` returns `Event date` and an absolute `Due dates` list; when the date text could be read two ways (`tam 15/1` without "am lich"), it returns both candidates and leaves the choice to the user. The app never picks a lucky day.

## Template planner

Templates in `templates/` hold the structure of an event type: sub-events, tasks with offsets from their sub-event, and money lines (per guest, a share of the budget, or a fixed amount) with deposit and balance dates. Three drafts ship today: `wedding_north` (dam ngo, an hoi, le cuoi, tiec cuoi, lai mat), `thoi_noi` and `tat_nien`. Each lists its sources and has `"reviewed": false` until someone who knows the customs signs it off; events built from a draft carry that warning. Template text is Vietnamese without diacritics. Money splits that are not from a source are marked as assumptions.

Flow:

1. `POST /dates/parse` with the user's words (`"ngay 14 thang 11 am lich"`) returns solar/lunar candidates; the user picks one. For a thoi noi, `POST /dates/thoi-noi` with the birth date lists the solar and lunar first birthday and the earlier dates some families use.
2. `POST /budget/check` with `template_id`, `guests`, `budget` and optional `sub_events` compares the budget with a floor: the low end of each sourced per-guest price times guests, plus fixed amounts. Lines priced only as a share of the budget have no reference price and are listed as not covered, so the real minimum is higher. Below the floor it returns the shortfall and options: the most guests that fit, optional sub-events to drop, or the budget to reach.
3. `POST /events` with `template_id`, the chosen `date`, `guests`, `budget` (as written, e.g. `"15-20tr"`) and optional `sub_events` creates the plan. Every task and payment gets an absolute date; tasks or payments already due, a budget below per-guest costs, and an unreviewed template come back as `warnings`. A budget below the floor is refused with the same numbers and options (400) unless the request sets `"accept_low_budget": true`.
4. `POST /events/{id}/shift-date` moves the event. Open tasks and unpaid payments move with it; done tasks and dates a person pinned stay put. The response lists the changes and the vendors to call.

## Sharing, reminders and date changes

- **Share links**: `POST /events/{id}/share-links` with a `label` ("Nha gai"), `role` (`viewer` reads; `helper` also claims open tasks and moves the tasks it claimed) and `include_money` (default off) returns a token once; only its SHA-256 is stored. People open `/s/{token}` with no account, claim a task with their own name (`POST /s/{token}/tasks/{task_id}/claim`) and mark it doing or done (`.../status`). A task owned by a named person or by another link cannot be claimed. Every change shows in the event's activity log as `share_link` with the link label and the name given. Links expire two weeks after the event unless `expires_on` says otherwise; `DELETE /events/{id}/share-links/{link_id}` revokes one. Unknown, revoked and expired links all answer 404.
- **Reminders**: open tasks and unpaid deposits or balances are reminded 7, 3 and 1 days before their due date and on the day. `GET /events/{id}/reminders?today=` previews them, `GET /events/{id}/digest?owner=` lists overdue, today and the next 7 days for one person. `POST /reminders/run` (off unless `PLANZ_JOBS_API=1`) is for a scheduler: each reminder is sent once (an outbox table remembers it), and a failed send is kept with its error and retried on the next run. The only channel built is the log; email, push or Zalo need a sender with the same `send(item)` shape.
- **Date change**: `POST /events/{id}/shift-date` with `"preview": true` lists what would move and the vendors to call, and saves nothing. With `expected_version`, the change is refused (409) if the event changed since the user looked.

## Command bar and questions

One text box tracks the event. Writes are never saved until the user confirms them.

- `POST /events/{id}/commands` with `{"text": "da coc nha hang 10tr"}` returns `proposed` (one option), `needs_choice` (several readings, e.g. `doi ngay sang 22/1` as solar or lunar, or two tasks that match), `not_understood`, or `answer` when the text is a question. Each option has a plain-words `preview` and a `proposal_id`.
- `POST /events/{id}/proposals/{proposal_id}/confirm` applies it; `/reject` drops it. Confirming one option closes the other readings of the same text. A proposal made before the event changed is refused with HTTP 409, so nobody confirms against stale data.
- `POST /events/{id}/ops` applies typed operations at once, for UI actions such as ticking a task. Operations: `set_task_status`, `assign_task`, `set_task_due`, `add_task`, `remove_task`, `record_payment`, `set_planned_amount`, `add_money_line`, `set_vendor`, `shift_event_date`. A batch is all or nothing, and every write bumps the event `version` and adds an `activity` entry.
- `POST /events/{id}/ask` answers the frequent questions with typed queries in code: money left, spent, income and contributions, overdue items, what is due today / tomorrow / this week, payments due, progress, tasks of a person. "con bao nhieu?" with no subject gets both money and tasks rather than a guess; questions about several events are pointed to the workspace list.

Rules in `modules/services/command_bar.py` handle the common updates (deposits, payments, contributions, quotes, done, assign, add, remove, date changes) in Vietnamese with or without diacritics, using a small synonym list ("nha hang" finds the catering line). The LLM is a fallback only for text the rules miss: it sees one event's ids, may only name ids that exist, and copies amounts and dates as text for the parsers in `utils/` to read. Every option is dry-run on a copy before it is offered. Without a working OpenAI key the rules and typed queries still work, and the fallback says it is unavailable.

The text-to-SQL agent behind `/chat` still answers questions about PlanZ projects in MySQL; the command bar works on events created from templates.

Events are stored as JSON documents in the same SQLite file as the conversation state (`GET /events/{id}`, `GET /workspaces/{id}/events`). Adding a template means adding a JSON file; a file that fails validation is skipped and logged, never served.

## Calling the API

For the team that calls this service. Everything else in this file is about how it works inside.

- **Address:** `http://<server>:9000` with `docker-compose.yml` (put HTTPS in front of it before it leaves a private network). `GET /healthcheck` needs no key and says whether the service is up.
- **Every request and response is JSON.** `GET /docs` lists every route with its fields and has an "Authorize" button to try them.
- **The key:** one value, given to you out of band. Keep it on your server. Never put it in a web page or a mobile app.

**Way 1: from your server (use this unless a browser must call directly).** Add one header:

```bash
curl -X POST http://<server>:9000/chat \
  -H "X-API-Key: $PLANZ_AI_KEY" -H "Content-Type: application/json" \
  -d '{"conversation_id": null, "project_id": "7", "user_id": 3,
       "workspace_link": "https://app.example/", "message": "Viec nao dang tre?"}'
```

```json
{"conversation_id": "b0c1...", "message": "<p>3 viec dang tre: ...</p>", "trace_id": 412}
```

- You have already checked that user 3 may open project 7; this service takes your word for both ids.
- `conversation_id`: send `null` to start, then send back the id you got, so follow-ups ("only the late ones") work. History is kept per project, user and conversation for 90 days.
- `message` in the answer is HTML limited to plain tags (`p`, `ul`, `li`, `a`, `strong`, `em`, `br`, tables); show it as HTML.
- Optional: `X-PlanZ-User: <user id>` on routes whose body names no user (`/try`, `/schedule`, `/events/...`), so each of your users gets their own rate limit instead of sharing yours.

**Way 2: from the browser.** Your server asks for a token for the signed-in user and gives it to the page; the page calls this service with it.

```bash
# on your server, after your own permission check
curl -X POST http://<server>:9000/auth/token \
  -H "X-API-Key: $PLANZ_AI_KEY" -H "Content-Type: application/json" \
  -d '{"project_id": 7, "user_id": 3, "workspace_id": "default", "ttl_s": 900}'
# -> {"token": "eyJ...", "token_type": "Bearer", "expires_in": 900}
```

```javascript
// in the page
const answer = await fetch("https://<server>/chat", {
  method: "POST",
  headers: {"Authorization": `Bearer ${token}`, "Content-Type": "application/json"},
  body: JSON.stringify({conversation_id, project_id: "7", user_id: 3, workspace_link, message}),
});
if (answer.status === 401) { /* the token expired: get a new one from your server and retry once */ }
```

- The token works only for the project, user and workspace it was made for; a request that names another gets 403.
- `ttl_s` is 60 to 3600 seconds, 900 when left out. Give at least one of `project_id`, `user_id`, `workspace_id`.
- The page's origin must be in `PLANZ_CORS_ORIGINS` on this server.

**What an error means.** Every error body has the same three fields: `{"error": "rate_limited", "message": "Too many requests: ...", "detail": ...}`. Branch on `error` (`unauthorized`, `forbidden`, `not_found`, `conflict`, `too_large`, `invalid_request`, `rate_limited`, `internal_error`, `unavailable`, `request_timeout`, or a model code such as `model_unavailable`) and show `message`. `detail` is what older versions sent (text, or for 422 the list of fields) and stays for clients that read it.

| Status | Meaning | What to do |
| --- | --- | --- |
| 401 | No key or token, a wrong key, or an expired or invalid token (`detail` says which) | Way 1: check the header. Way 2: get a new token and retry once. |
| 403 | The token is for another project, user or workspace, or the route is for operators | Do not retry; the request names something the token does not cover. |
| 409 | A `choice` whose options are no longer open | Disable those buttons; the user asks again. |
| 413, 422 | The request is too long or a field is missing or malformed (`detail` names the field and the limit) | Fix the request. |
| 429 | Too many requests from this caller this minute (`Retry-After` header, seconds) | Wait, then retry. |
| 500 | The request failed inside the service (`detail` names the kind of error) | Report it with the time of the call; the server log has the rest. |
| 503 | The AI model or the service is unavailable, or sign-in is not configured | Retry in a few minutes. |
| 504 | No answer within the time limit | Retry once. |

The routes: `/chat`, `/report` and `/chat/feedback` for a stored project; `/try`, `/schedule`, `/description`, `/dependency`, `/budget_category` for planning a new event; `/templates`, `/events/...`, `/dates/...` for the template planner. Bodies are shown below and in `/docs`.


### Options in chat answers

When a message fits several things in the event (three people share a first name, a name is misspelled, the words fit two tasks), `/chat` returns the candidates as `options`, so the page can show buttons and the user does not have to type a second time. The candidates always come from the event's data, never from the model, and a click is resolved on the server by its key. Two more cases use the same field: a first message that names nothing ("sao r a", "any news?") gets `mode: "required"` with the parts of the event the data has something for (overall status, the asker's own tasks, budget, deadlines in the next 7 days, each with its figure as `detail`), and a follow-up that could mean the part the previous turn was about or the whole event ("con bn tien") is answered for one reading and offers the other as one `suggested` item ("The whole event" or "Only category Venue").

```javascript
// request: two optional fields
{conversation_id, project_id: "7", user_id: 3, workspace_link, message,
 accept_options: true,                       // this client draws buttons
 choice: {id: "ch_3f9a1c", key: "2"}}        // only when the user clicked an option; message may be ""

// response: two more fields, both null on an ordinary turn
{conversation_id, message: "<p>...</p>", trace_id,
 picked: null,                               // {id, key} when this turn answered an option, clicked or typed
 options: {id: "ch_3f9a1c", mode: "required", question: "\"Mai\" fits several people. Which one do you mean?",
           allow_text: true,
           items: [{key: "1", label: "Mai Tran", detail: "14 tasks", type: "person"},
                   {key: "2", label: "Mai Le", detail: "3 tasks", type: "person"}]}}
```

- **What to draw.** Always show `message`, then one button per item (`label`, with `detail` under it). `mode: "required"`: the chat cannot answer without a pick and `message` is the question. `mode: "suggested"`: `message` is an answer, or a question the chat asked in its own words; show `question` as a small line above the buttons ("did you mean", "quick pick"). `detail` is the one fact that tells the items apart: a row count, a person's role, or an expense's date and amount; it can be empty. `label`, `detail` and `question` are plain text, not HTML. `type` is `person`, `task`, `expense`, `category`, `milestone`, `role` or `reading`, for an icon. There are 1 to 6 items.
- **A click.** Send the next `/chat` request with `choice` (the `id` of the options and the item's `key`) in the same conversation. The answer is a normal chat answer and can carry new options.
- **Typing instead.** The input stays usable. Keys are "1" to "n" in the order shown; a typed number ("2") or the exact label picks that option (a label two items share picks neither), and the answer's `picked` says which one, so the page can mark it. Anything else is a normal message.
- **One turn only.** Options belong to the answer that carried them; they do not expire with time. After the next answered message of that conversation, a click on them gets `409` ("This choice is no longer open"): disable old buttons once the user has answered. A request that fails (429, 5xx) or a refused click changes nothing: the options that were open stay open.
- **A client that does nothing.** Without `accept_options` the same question arrives in `message` as a numbered list, so a page that knows nothing about options keeps working; `options` can be ignored.

`demo/chat/` is a small page that shows all of this (plain HTML, CSS and JavaScript, no build step). Its mock mode needs no server: `python -m http.server --directory demo/chat`. To try it on the real chat code with a sample event, see `tests/realistic/chat_server.py`.

## Example requests

```python
# Suggest an event from a short brief
client.post("/try", json={
    "conversation_id": "user123",
    "message": "Plan a baby shower at home for 20-40 guests on March 25, 2025",
})

# Ask about a stored project
client.post("/chat", json={
    "conversation_id": "user123",
    "project_id": "1",
    "user_id": 66,
    "workspace_link": "https://testing.com/",
    "message": "Show me all tasks that are currently in progress",
})

# Assign budget categories to tasks
client.post("/budget_category", json={
    "message": ["Venue scouting and selection", "Catering arrangement", "Live music booking"],
})
```

```python
# Build a schedule, then edit it in the same conversation
client.post("/schedule", json={"conversation_id": "user123",
                               "message": '{"purpose": "dam cuoi", "guests": "300", "budget": "350tr"}'})
client.post("/schedule", json={"conversation_id": "user123",
                               "message": '{"Additional information": "Bo dong in thiep, them thue MC 1tr5"}'})
```

```python
# Rate a chat answer: /chat returns conversation_id and trace_id
client.post("/chat/feedback", json={"conversation_id": "user123", "trace_id": 412, "rating": "down",
                                    "comment": "sai han chot", "project_id": "1", "user_id": 66})
```

Request formats for every endpoint are in `modules/routers/models.py`.

## Traces and error analysis

Every model step (chat resolve / classify / generate query / answer, plus each query run with its SQL checks; intake classify / extract / suggest, schedule budget advice / generate / check revise / budget revise / summary / edit, command bar, questions) writes one row to a `traces` table: workflow, step, model, a hash of the prompt, input, output, code checks (for example `deadlines_parse`, `within_budget`, `understood`), latency and errors. Command-bar traces also get the user's outcome: `confirmed`, `rejected`, `stale` or `failed`.

The table lives in `PLANZ_TRACE_DB` (default: the state DB). `PLANZ_TRACES=off` stops recording; if SQLite cannot be opened, recording turns itself off and `/traces` says why. Traces contain user text and event data: keep the file private and do not commit it.

**Tokens and cost.** Every chat model built in `llm.py` carries a callback that adds the prompt and completion tokens of each call to the trace span it runs in, so a trace row also has `llm_calls`, `prompt_tokens`, `completion_tokens` and `cost_usd`. Prices come from `PLANZ_LLM_PRICES`, USD per million tokens as `model=input/output`, comma-separated (`gpt-6-luna=0.10/0.40,gemma4:12b=0/0`; the numbers here are an example, take the real ones from the provider's price page). A dated model name uses the price of its family; a model with no price is counted in tokens and its cost stays empty, as does the cost of a step that mixes priced and unpriced calls. Cached-input discounts are not applied, so the figure is an upper estimate. `GET /traces/usage?days=7` sums calls, tokens and cost per workflow and model. Model calls made outside a trace span (`/description`, `/dependency`, `/budget_category`) are not counted.

**Feedback.** `/chat` returns `trace_id` (the newest trace the turn wrote; `null` when traces are off) next to `conversation_id`. `POST /chat/feedback` stores `rating` (`up` or `down`) and an optional `comment` against either id; `GET /traces/feedback` lists them with counts. A rating that cannot be saved answers 503 instead of being dropped. A `trace_id` that belongs to an answer for another project or user is not attached: the rating is saved under the `conversation_id` alone, or refused with 404 when no `conversation_id` was sent.

**Retention.** Traces older than `PLANZ_TRACE_RETENTION_DAYS` days (default `90`, `0` keeps them for ever) are deleted, at most once a day, when a new trace is recorded. Feedback rows are kept.

Weekly loop (about 30 minutes):

1. Set `PLANZ_TRACE_ADMIN=1` (the review API is off by default: traces hold every project's text, so a project token does not open it).
2. `GET /traces/sample?n=30&workflow=schedule` returns unreviewed traces at random; `GET /traces?outcome=rejected` lists what users turned down.
3. For each one, `POST /traces/{id}/review` with a short `failure_type` (`"ok"` if nothing is wrong) and a note.
4. `GET /traces/failure-types` counts the labels. Turn the top ones into `tests/failure_set.json` cases and, where possible, a code check, not a longer prompt.

## Tests

`tests/failure_set.json` collects inputs that broke or misled earlier versions: Vietnamese amounts, effort strings, solar and lunar dates (no year, leap month, day 30 in a 29-day month, ambiguous `15/1`), relative deadlines, command-bar updates and questions, edits, budget checks, mourning topics, and multi-turn intake. `tests/test_sql_agent.py` runs the chat agent against a small SQLite database. `tests/fake_planz.py` is a fake PlanZ database that runs the agent's MySQL through sqlglot; every few-shot example must pass the guard and run on it. `tests/sql_gold.json` holds 42 questions (22 basic, 20 hard), each in English and Vietnamese, with the rows a correct answer needs and the fixed query that should answer it (or none); offline, the reference queries and fixed queries are checked against them, and `PLANZ_LIVE_EVAL=1 pytest -m live tests/test_sql_gold.py` scores the real agent (`PLANZ_GOLD_LANG=en` or `vi` for one language). Add a case for every new bug.

GitHub Actions (`.github/workflows/tests.yml`) runs the deterministic tests on every push and pull request, installing `requirements-lock.txt` (exact versions; the loose `requirements.txt` makes pip backtrack for many minutes). After changing a dependency, build a clean venv from `requirements.txt`, run the tests in it, and write `pip freeze` into `requirements-lock.txt` under its comment lines; `pip check` must pass. `requirements.txt` carries the lowest versions that hold the security fixes GitHub reported (December 2026).

```bash
pytest tests                                    # deterministic cases, no API key, about 30 seconds
PLANZ_LIVE_EVAL=1 pytest -m live tests          # live cases against the real agents (OPENAI_API_KEY or a local model)
```

The live cases check invariants (three tables, totals that match their rows, the user's budget kept, one row fewer after a delete, details kept across turns), not exact wording. `PLANZ_EVAL_MODEL` picks the model (default `gpt-4o-mini`).

### Realistic chat eval

`tests/realistic/` scores `/chat` end to end on 250 chat messages in 78 sessions, written by ChatGPT to sound like real users (Vietnamese with and without accents, English, mixed; follow-ups, ambiguous questions, out-of-scope requests, small talk) over one wedding project (`data/dataset.json`, loaded into a fake PlanZ database with a decoy project). `data/refs.json` holds the reference rows for every answerable message, drafted by gpt-5.4 and checked by hand; do not regenerate it (it cost about $5). `data/audit_items.json` lists 17 references still in doubt.

```bash
venv/bin/python tests/realistic/e2e_real.py run tests/realistic/data/refs.json out.json   # paid API, see the script
venv/bin/python tests/realistic/rows_ok.py out.json            # rows that match the reference count as right
python3 tests/realistic/grade_dump.py out.json 0 40            # the rest, printed compactly for grading
python3 tests/realistic/grade_summary.py out.json grades.json  # totals by kind, language and query path
```

Results (Dec 2026, in `results/`): old flow 20%, query builder 37% (both graded by gpt-5.4), action flow 52% on gpt-4o-mini and 79% on gpt-6-luna, then 82% on gpt-6-luna after the "me" guard, milestone dates and the deleted-column rule (`action-gpt6luna-v3.json`; graded by Claude, which agreed with gpt-5.4 on 89% of a calibration subset; answers whose rows did not change kept their earlier grade). With grounding and the checks in code: 89% on these 250 messages (223 and 224 in two runs; `harness-gpt6luna-dev-run1.json`, `-run2.json`) and 68% on the held-out event below, up from 60% for the code before (`heldout-gpt6luna-before.json`, `heldout-gpt6luna-harness.json`). With the ask-or-answer rule on top: 218 and 221 on the dev set and 69% on the held-out event (`askrule-gpt6luna-dev-run1.json`, `-run2.json`, `heldout-gpt6luna-askrule.json`), the same within noise. Two runs of the same code differ on about 6% of messages, so a version is judged on two runs. With code asking back on shared first names and the "me" check on model-written SQL, it stayed at 82% (`action-gpt6luna-v4.json`): questions with two people of one name went from 58% to 68%, and the rest moved within run-to-run noise.

#### Legacy grading that can be repeated

Two runs of the same code are right on 102 and 104 of 119 messages, but 8 messages (7%) are right in one run and not in the other, and the action step gives another action for 8% of messages from the same prompt. Two graders agree on 93% of answers. So a gate keeps grades by (message id, answer text), gives every answer two graders and a third when they disagree, and runs a version more than once:

```bash
venv/bin/python tests/realistic/rows_ok.py run.json                         # rows that match count as right (builder and SQL paths)
venv/bin/python tests/realistic/grade_store.py todo /tmp/g 4 run.json ...   # sheets and grader prompts for answers still missing a grade
venv/bin/python tests/realistic/grade_store.py merge /tmp/g 4               # add the graders' files to results/grades/store.json
venv/bin/python tests/realistic/grade_store.py report tests/realistic/behaviour_labels.json base.json run1.json run2.json
STAGE_SAMPLE=2 venv/bin/python tests/realistic/stage_eval.py route r2.json  # the action step again, cached apart
venv/bin/python tests/realistic/stage_eval.py stability r1.json r2.json r3.json
```

Run-to-run spread is a diagnostic, not a universal significance threshold; comparisons need a fixed protocol and uncertainty appropriate to conversation/event clusters. `E2E_SHARD=k/n` splits a run by session over n processes (`e2e_real.py join` puts the parts together), and `tests/realistic/run_table.py` prints accuracy, speed, tokens and cost of every saved run (the table in `PROGRESS.md`, "Numbers for reports").

#### Final-answer evaluation v2

`answer_eval.py` is the preferred tool for new final-answer audits. The commands above
and `grade_store.py` retain the **legacy** rubric so old numbers remain reproducible.
Legacy row matching is not a certificate that the final answer is correct, and its
language-insensitive grades must not be mixed with v2 grades.

V2 is offline: it reads saved run JSON, creates blinded review sheets, merges independent
reviews and reports metrics. It does not import the application, connect to MySQL,
load credentials, call a model or generate new chatbot answers. Implementation status
(2026-12-09): tests pass (PROGRESS.md, "Final-answer evaluation v2"); run with event data in every sheet, results there.

What changes in the measurement:

- Every scored final answer is reviewed, including builder/SQL answers whose rows match.
  Full answers and both sides of earlier conversation turns are retained, without truncation.
  `score: false` turns provide context but do not enter the denominator.
- Content, response language, interaction choice, unsupported factual claims, unnecessary
  clarification and per-turn resolution are distinct fields. Errors in an overview or a
  refusal count too; no route is automatically considered safe.
- `strict_right` requires right content, appropriate language and interaction, and no
  material unsupported assertion. `resolved_correctly` additionally requires the user's
  goal to be satisfied on this turn. A correct clarification is not a completed task.
- `data_rows_match_only` is a diagnostic on the stored `rows_ok` values, reported separately.
  It is not recomputed and never grants a right answer grade.
- Each answer needs two independent matching reviews, with a third on disagreement.
  Any reference doubt stays pending. Three different judgments also stay pending; do not
  keep adding graders until a desired verdict wins. Resolve the reference/rubric instead.
- Missing reviews are not counted as wrong or safe. Every rate includes its denominator,
  reports show pending cases, and `meets_85_strict` is null until grading is complete.
  `confirmed_right_over_all` is only a lower bound while cases remain pending.
- Reviews are cached by the rubric, dataset, reference date, full context, reference,
  language expectations and final answer, in an explicit v2 store. Legacy stores are rejected.
  Changing reference expectations creates new keys; it cannot silently preserve old grades.
- Paired runs must contain the same scored ids, user tasks and references. Incomplete earlier
  context and duplicate ids/turns are rejected. Comparison reports count gains and losses
  only on adjudicated pairs. No p-value or population confidence interval is claimed.

**First validate offline (commands for Claude; not run in this implementation):**

```bash
PLANZ_LIVE_EVAL=0 PLANZ_CHAT_SEMANTIC=0 venv/bin/python -m pytest -q -m 'not live' tests/test_answer_eval.py tests/test_grade_store.py
PLANZ_LIVE_EVAL=0 PLANZ_CHAT_SEMANTIC=0 venv/bin/python -m pytest -q -m 'not live' tests
```

The first command covers false final answers despite matching rows, language errors,
unsafe claims on non-query routes, incomplete grading, context preservation, cache
invalidation, reviewer identity, disagreement/reference handling, paired input validation,
immutable packets, behaviour labels and bounded review sheets. The second checks regressions.
Both pass (2026-12-09).

**Then regrade saved development answers without running the chatbot:**

```bash
venv/bin/python tests/realistic/answer_eval.py prepare work/answer-v2-dev2 \
  --dataset dev2 --today 2026-12-03 \
  --run tests/realistic/results/qs-dev2-gpt6luna.json \
  --run tests/realistic/results/qa-dev2-gpt6luna.json
venv/bin/python tests/realistic/answer_eval.py sheets work/answer-v2-dev2/packet.json \
  work/answer-v2-dev2/sheets --size 20
```

Use the dataset's reference date, not the current date. The date above is for the saved
dev2 evaluation fixture; check the fixture if it has changed. Each preparation needs a
new output directory. Packet files are immutable. Optional `--key path.jsonl` requires a
complete answer key; `--expectations path.json` can override language, accepted responses
and success criteria and add behaviour/family labels.

Give each `sheet-NNN.json` and corresponding `template-NNN.json` to two fresh, independent
reviewers A and B. They read the rubric embedded in each sheet and save complete review
JSON files, keeping `packet_id` and case labels. Do not give reviewers `private_map.json`,
run/model labels or peer votes. A sheet has at most 20 cases by default; each still contains
its full context, so reduce `--size` if necessary instead of truncating evidence.
The script does not launch reviewers. Separate model instances are not proof of independent
bias; use human calibration before making a product-quality claim.

Merge completed sheets **sequentially**, using the same stable reviewer identity for one
reviewing pass. For example, after A and B have actually produced their first sheet:

```bash
venv/bin/python tests/realistic/answer_eval.py merge work/answer-v2-dev2/packet.json \
  work/answer-v2-dev2/a-001.json --reviewer reviewer-a --store work/answer-v2-store.json
venv/bin/python tests/realistic/answer_eval.py merge work/answer-v2-dev2/packet.json \
  work/answer-v2-dev2/b-001.json --reviewer reviewer-b --store work/answer-v2-store.json
venv/bin/python tests/realistic/answer_eval.py report work/answer-v2-dev2/packet.json \
  work/answer-v2-dev2/private_map.json --store work/answer-v2-store.json \
  --out work/answer-v2-dev2/report-first.json
```

Repeat merge for every completed sheet. A repeated identical vote is a no-op; changing
an existing reviewer's vote is rejected. Reports need a new output filename, never an
overwrite. After both passes, create third-review sheets only if disagreements remain:

```bash
venv/bin/python tests/realistic/answer_eval.py sheets work/answer-v2-dev2/packet.json \
  work/answer-v2-dev2/third --size 20 --disagreements work/answer-v2-store.json
```

Have reviewer C independently review those sheets, merge with `--reviewer reviewer-c`,
then produce a new report. Reference issues are deliberately excluded from this third-vote
shortcut. Independently resolve the disputed expectations and freeze a new packet. Do not
edit a packet or copy cached grades to make an inconvenient case pass.

**Behavioural research contract.** `behaviour_contract.example.json` is a draft authoring
contract, not a runnable new benchmark. Replace the placeholder ids with real message ids,
ground criteria in event data and independently review them before setting `reviewed: true`.
Without a contract, existing `wants`/`accept` fields are frozen as-is and behaviours are
reported as `unlabelled`; the tool does not invent labels or certify the old references.
Language slices are `vi`, `vi_no_diacritics`, `en`, and `mixed`. For explicit language
requests, set `expected_language` accordingly. Mixed-language requests otherwise use
`match_user`, allowing ordinary loanwords and names.

The contract describes ownership, scope carry/reset, correction, entity resolution,
business meaning, dates, negation, aggregation, ranking, lookup completeness, answerability,
decision support and acknowledgement. `equivalent` families preserve meaning while varying
wording/language; `contrast` families deliberately change one semantic requirement. Each
member needs grounded expected facts. Family reports measure correctness of the members,
not equality of SQL strings or two equally wrong answers.

Before another tuning round, collect naturally authored Vietnamese/English task conversations
as well as matched paraphrases; observe reformulation, clarification, abandonment and task
completion. Split by event, participant, conversation and semantic family. Synthetic coverage
must remain labelled synthetic. A small exploratory study is not a population accuracy claim.
Use gold substitutions at one stage at a time to locate bottlenecks before choosing runtime
changes. Human studies, gold-substitution runners, new scenario generation, whole-dialogue task
completion scoring and cluster-aware statistical inference are **not implemented in v2**.

Regrading saved outputs changes the measuring instrument, not the assistant. Establish a new
v2 baseline; do not compare a strict v2 percentage directly with legacy 83%. Keep 85% as a
near-term engineering milestone and 95% as a long-term ambition with an explicit task scope.
Report answered coverage beside accuracy on answered turns. Repeated holdout use is not invalid
at a fixed number of runs, but adapting code/selection to its scores introduces selection bias.
Fresh live evaluation follows only after offline checks and reference review, using a fixed
model/configuration, a new event split, repeated runs and a separately agreed API spend cap.


#### Scores per stage

Each `/chat` result carries a `trace` (first and final action, the spec, whether an observation forced a revision, the path that made the answer, the grounding lines the model saw). `e2e_real.py summary` uses it to score three stages apart, so a change can be traced to the step it fixed or broke: the decision (path against the reply types the message accepts), the rows (against the reference), and the reply (the judge's grade and the reply type it saw).

```bash
venv/bin/python tests/realistic/e2e_real.py para tests/realistic/data/refs.json tests/realistic/heldout/paraphrases.jsonl para.json
venv/bin/python tests/realistic/e2e_real.py robust out.json para.json   # same grade on a message and its rewording?
```

`heldout/paraphrases.jsonl` rewords 30 dev messages (same meaning, other words). An answer that is right only for the original wording is fitted to the words.

#### One stage at a time

`tests/realistic/stage_eval.py` scores a stage alone, so a change is measured where it acts and not through a full paid run. It needs `behaviour_labels.json` (what each message asks for) and `gold_specs.json` (for 129 list, count and ranking questions of dev and dev2: the query spec that returns the reference rows, or the reason no spec can).

```bash
REAL_DATA=dev2 venv/bin/python tests/realistic/stage_eval.py build              # gold spec in, reference rows out (no API)
REAL_DATA=dev2 venv/bin/python tests/realistic/stage_eval.py find               # is the task behind the answer found? (embeddings cached)
REAL_DATA=dev2 venv/bin/python tests/realistic/stage_eval.py find out.json      # the same with the action step's wording from a route run
REAL_DATA=dev2 venv/bin/python tests/realistic/stage_eval.py route out.json     # the action step alone (about 0.07 USD; cached by prompt)
venv/bin/python tests/realistic/stage_eval.py compare before.json after.json    # two route runs, message by message
```

`route` replays the earlier turns of each session from a logged full run, so two versions are scored on the same conversations, and it caches the model's answers by prompt: a rerun with the same prompt costs nothing. `compare` prints what was gained and lost with a sign test, so a difference of a few messages is not read as a gain. `tests/test_gold_specs.py` runs the `build` stage in the offline suite.

#### Held-out set

`tests/realistic/heldout/` is a second event the chat code and prompts were not tuned on until 2026-12-07, when its failures were read and fixed (it is a tuning set since; see PROGRESS.md): a company year-end party (`data/dataset2.json`: 250 tasks, 18 people with two shared first names, deleted tasks, descriptions that hold facts) and 120 messages in 38 sessions by 7 personas (`heldout_messages.jsonl`). A number for an event the chat has never seen now needs a new event made the same way; keep that one for measuring, not for finding things to fix.

- Every message has `accept`: the reply types that count as right (`answer`, `answer_with_assumption`, `ask`, `not_stored`, `decline_write`, `chat`).
- Two keys, written apart: `answer_key.jsonl` from the message alone (no hints), and `refs.json` from reference SQL (`ref_sql.jsonl`) written from `wants` and run on the database. `compare_keys.py` lists where they differ. It flags 32 of 120; read by hand, these are extra detail in one key (a total row, a second related task) or a second fair reading, and no number was in conflict. Where the keys read a message differently (mostly "my tasks": assignee only, or also tasks the person helps on) the second reading is `alt_sql`, and `accept` was widened on 7 messages.
- All of it was written in ChatGPT (prompts in `heldout/prompts/`, steps 1 to 7), so it cost no API calls. `check_messages.py` validates a message file.

```bash
REAL_DATA=heldout venv/bin/python tests/realistic/gen_refs.py from-sql tests/realistic/heldout/refs.json \
    tests/realistic/heldout/ref_sql.jsonl tests/realistic/heldout/heldout_messages.jsonl   # rebuild refs, no API
REAL_DATA=heldout venv/bin/python tests/realistic/e2e_real.py run tests/realistic/heldout/refs.json out.json
```

#### Second dev set

`tests/realistic/dev2/` is a third event, used for tuning: a two-day tech conference in Da Nang 16 days before it opens (`data/dataset3.json`: 257 tasks, 22 people with two shared first names, 72 expenses) and 119 messages in 35 sessions by 7 personas (`dev2_messages.jsonl`). The first dev event is small (55 tasks, 9 people), so a rule that only works on a small event could not be seen there; this set is the size of the held-out event and may be read freely, which keeps the held-out set for measuring.

- Data and messages were written in ChatGPT with the prompts in `dev2/prompts/` (the held-out prompts with another event and other persona cards). The reference SQL (`ref_sql.jsonl`) was written from `wants` by Claude and run on the database until each query returned what `wants` says; there is no blind answer key here.

```bash
REAL_DATA=dev2 venv/bin/python tests/realistic/gen_refs.py from-sql tests/realistic/dev2/refs.json \
    tests/realistic/dev2/ref_sql.jsonl tests/realistic/dev2/dev2_messages.jsonl   # rebuild refs, no API
REAL_DATA=dev2 venv/bin/python tests/realistic/e2e_real.py run tests/realistic/dev2/refs.json out.json
```

#### A set kept for measuring

`tests/realistic/unseen/` is a fourth event that nobody tunes on: a charity road race (`data/dataset4.json`) and 360 messages, 30 from each of 12 personas. The held-out event stopped being a clean ruler once its failures were read, and 120 messages move by 6 to 8 between two gradings, so this set is three times larger and is written by question type, not freely: every persona has a fixed number of messages per intent of `behaviour_labels.json` (list 5, field 4, note 4, count or sum 3, yes or no 2, ranking 2, comparison 2, overview 2, not stored 2, write request 2, small talk 2), at least 4 refinements and 5 same-topic follow-ups, and exactly 4 messages that cannot be answered without asking back.

- It is made in ChatGPT with the prompts in `unseen/prompts/` (steps 1 to 4, 6 and 7; each file starts with how to use it). The reference SQL is written there too, from `wants` and the schema, so the session that develops the chat never reads the messages.
- Each line carries `intent`, `turn_role` and `ambiguity`; `kind` follows from them. `heldout/check_messages.py` checks ids (`u<persona><session>-t<turn>`), labels and the quotas per persona.
- Rule of use: run it, read the totals and the totals per question type, and stop there. A failure that is opened to find something to fix turns this set into a tuning set like the last one.

```
venv/bin/python tests/realistic/heldout/check_messages.py tests/realistic/unseen/data/dataset4.json tests/realistic/unseen/chat_P01.jsonl
REAL_DATA=unseen venv/bin/python tests/realistic/e2e_real.py run tests/realistic/unseen/refs.json out.json
```

The set as built on 2026-12-08: 24 people (one first name shared by three, one by two), 7 milestones, 13 budget categories, 260 tasks (9 deleted), 75 expenses; 360 messages with the quotas above met exactly and no problem from the checker; 262 messages have a reference query (17 of them are overviews with no query by design), the other 98 expect a question back or a reply without data. The reference queries and a blind answer key written without `wants` agree by code on 226 of 360; the 134 others were sorted and none showed a wrong reference (PROGRESS.md has the breakdown and what was only sampled).

Baseline, `main` on gpt-6-luna, one run on 2026-12-08: 288 of 360 right (80%, 83% when reweighted to the held-out mix of question types), 31 wrong stated as fact (9%), 0.37 USD. Run steps for a later version: `e2e_real.py run` (with `E2E_SHARD=k/n` and `E2E_MAX_USD`), `e2e_real.py join`, `rows_ok.py`, then `grade_store.py todo`, `merge` and `report` with graders that work from `unseen/answer_key.jsonl` and report counts. PROGRESS.md has the table per question type.

#### Question types

`tests/realistic/behaviour_labels.json` labels every message of the three sets with what the user wants: intent (a stored field of one item, a fact in a task's notes, a list, a number, a ranking, a comparison, a request to change data, something the app does not store, small talk), whose rows, time, the role of the turn and whether the message is unclear. The codebook is in the file. The labels give the share of each kind of question and its score (table in `PROGRESS.md`), and they are the answer key for scoring the action step alone. Held-out labels are for counting only.

#### Lookup by meaning

Word match misses a task whose words differ from the question's (another language, a synonym, a fact kept in the notes under an unrelated title). `semantic.py` keeps one embedding per task (title and notes), cached in memory per project and refreshed only for rows whose text changed, and adds the three nearest tasks to what the action step sees. It uses the embedding model of `modules/services/llm.py`. A failure is logged and the chat goes on with word match alone; `PLANZ_CHAT_SEMANTIC=0` turns the lookup off (the tests do).

#### Find then read

A question about one item (one of its fields, a fact in its notes, a yes/no about it) is the `lookup` action: the model names the thing in a few words (`find`) and writes no spec. Code then searches (`grounding.search_items`): clear word matches first, then the items the previous answer showed, then the rows nearest in meaning, for tasks, expenses, milestones and budget categories, under the user's words and the model's naming of the thing. `query_builder.item_details` reads the full rows of up to 12 candidates and a short answer step (`LOOKUP_ANSWER_PROMPT`) answers from the one that holds the answer, names it, and says "not recorded" when none does. The items it used are returned as `rows` and kept for the next turn; the trace has `path: lookup` with the candidates, the items used and `found`. When the search finds nothing or the answer step fails, text-to-SQL takes the question and the reason is logged. Lists, counts and rankings stay with the query spec.

#### Whose rows

"Check ho c" asks a favour; "viec cua c" asks for the user's own tasks. The action step sets a "me" filter for both, so every "me" filter in a spec is settled by one small question of its own (`chat_action.WHOSE_PROMPT`: own / continues the previous question / not own), asked with the user's previous message and nothing else to decide. The filter stays for "own", and for a follow-up of a turn that was about the user's rows; otherwise code removes it. It is asked at most once per turn, only when a spec or the SQL keeps the asker's rows, and a failed call keeps the model's filter and logs why. The same answer says which part the user plays on those tasks (`part`: any, assignee, collaborator, not_assignee) and that replaces the spec's `person_part`: with reasoning the action step wrote "assignee" for a plain "what am I on" and lost the tasks the user helps on. A task spec with no person, from a message with a first-person word, is asked about too, and the filter is added when the answer is "own" (the word only triggers the question). The trace says what happened (`self`: own, continued, dropped, unchecked or added). A plain count of 1 to 10 tasks or expenses is answered with the rows themselves (`query_builder.SMALL_COUNT`), so "any overdue task nobody took?" names the two tasks. Asking the action step for its evidence inside the same answer, or asking it a second time to "quote the words or remove the filter", lost filters the user had asked for (numbers in `PROGRESS.md`).

One person's tasks in both parts ("task cua e", "viec cua Khoa") come back with a `part` column (leads / helps), the led ones first, and the counts of each (`query_builder.LEAD_HELP`); the answer gives the two apart, so "13 tasks are yours" no longer stands for 3 led and 10 helped. An overview of one person is the work they lead. A team ("HR", "media team") is every role whose title covers it (`role: "A | B"`), not title words and not a question back. Two rules keep an empty result from being said as a fact: a deadline window from today on, on overdue or late tasks, is dropped (`chat_action.impossible_period`, trace `period_dropped`); and when a spec finds nothing with filters copied unchanged from the previous turn (milestone, category, role, priority, title words, dates), it runs again without them, answers the wider set, says the reading it took and that the narrow one has none (trace `carried_dropped`).

#### What the chat stores, what it cannot do, and the overview

`capabilities.py` holds as data what the app stores for an event, what it does not (phone numbers, guest lists, invoices, weather) and what the chat cannot do (it is read only). The action step reads that table in its prompt and only decides the kind of reply (`reply_kind`: not_stored, decline_write or chat); for the first two, code sends the fixed sentence from `capabilities.reply`, so the reply is the same on every run and never holds a guessed fact. "How is the event going", "what needs attention" and "what should I do first" are the `overview` action: `overview.event_overview` computes the figures with a fixed set of queries, `attention_points` orders what is late, overspent or coming up, and one call writes the answer or the advice from those figures only. If that call fails the points are sent as a plain list; if no figure can be read, text-to-SQL answers. Text-to-SQL is chosen by code as well as by the model: a spec that says what it cannot express (`unsupported`) is sent there whatever the action label (`chat_action.needs_sql`), and the SQL writer gets a context block (the user's words, the previous question and filters, this turn's filters, who is asking, user ids) and the data rules generated from the builder's own constants (`query_builder.DATA_RULES`). Few messages need it: the spec can name a second person on the same task (`also_person`) and a title to leave out (`not_text`), and a question that sets two figures against each other (two periods, spending against a budget, done out of all, the days between two deadlines) is two specs (`ChatAction.spec2`): code runs both and computes the difference, the percentages, the sum and the days (`query_builder.figure`, `combine`), and the answer copies them. When a side has no single figure, text-to-SQL answers with both sets of filters. The same question about a part of the event ("what should I do first this week", "anything at risk before the rehearsal") is `overview` with a spec for that part: the builder lists its open tasks, `overview.scoped_overview` computes the same figures from them, and the answer says which part it covers (`trace.overview_scope`); a part the builder cannot place falls back to the whole event. Code writes the first line of every overview (`overview.status_line`): for the event, days to its deadline, tasks done of all, open and overdue, budget spent; for a part, its tasks done of all (`part_figures` counts them by status), its budget when it is a category and its due date when it is a milestone. "Who should I chase" and "is anyone carrying too much" get a ranking of people computed by code and written under that line (`ranking_point`, `ranking_line`); a period that starts today or earlier ("from now to the weekend") counts open tasks due by its end, overdue ones included (`chat_action.overview_scope`); and "are we on track / will we make it" ends with one fixed line saying the figures show status, not a forecast (`verdict_note`, `trace.overview.verdict`). A lookup whose words fit several items ("the task due yesterday" when two were due) answers from the most likely one and names the others in a last line written by code (`LookupAnswer.others`, `checks.other_items_line`).

## Project structure

```
app.py                    # FastAPI entry point
modules/
  routers/                # chat_router (/chat, /report), feedback_router (/chat/feedback), trial_router, plan_router (templates, events, reminders), share_router, trace_router, models
  services/
    graphs/               # event_suggestion, event_schedule, event_database agents
                          #   event_database/chat_tools.py: fixed queries tried first; sql_guard.py: checks on model-written SQL; html_safe.py: allowlist for the HTML of an answer;
                          #   value_hints.py: names behind 0-row answers; memory.py: chat history
                          #   grounding.py: what a chat message points to in the event's data; checks.py: checks on the
                          #   model's action and spec, coverage table of the spec's fields
    tools/                # budget_category, dependency, task_description, weekly_reporter
    chain/                # summary chains
    common.py             # shared helpers, few-shot example merging, example indexes built on first use
    auth.py               # who may call: server keys and user tokens (off / warn / enforce), scope checks, rotation, CORS, CLI helper
    limits.py             # request sizes, per-caller rate limit, request deadline
    log_files.py          # PLANZ_LOG_DIR: where the SQL agent's log file goes
    schedule_ops.py       # totals, typed edits, budget check and due dates, in plain code
    budget_fit.py         # budget floor from template prices, revise loop for over-budget schedules
    schedule_checks.py    # schedule checks, code-only fixes, revise loop for the rest
    intake.py             # /try: event type, detail states, next required detail, form check
    share_links.py        # share links for people without an account, guest view
    reminders.py          # D-7/D-3/D-1/D-0 reminders, digest, outbox, log sender
    trace_store.py        # one row per model step, checks, user outcomes, review labels, tokens and cost, retention, feedback
    state_store.py        # SQLite checkpointer, /try intake store and event store
    llm.py                # builds every chat model and embedding: OpenAI or a local OpenAI-compatible server
    event_model.py        # event, sub-events, tasks, money lines, vendors, people
    template_planner.py   # template loading, plan building, date shift, thoi noi date options
    event_ops.py          # typed writes, validation and the activity log
    command_bar.py        # text -> proposed ops (rules, then LLM fallback)
    event_queries.py      # typed queries, scoped LLM fallback for other questions
templates/                # event-type templates (JSON)
utils/                    # config.yml, settings, db_engine (MySQL pool settings), vn_parsing, vn_dates, lunar
tests/                    # failure set, deterministic tests, opt-in live eval
```
