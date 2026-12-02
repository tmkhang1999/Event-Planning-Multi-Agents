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
| Utility tools | Budget categories, task dependencies, task descriptions, weekly reports | `/budget_category`, `/dependency`, `/description`, `/report` |

## Example outputs

| Event Suggester | Event Planner | Event Database |
|---|---|---|
| <img src="assets/detail_suggestion.png" alt="Suggested event details"/> | <img src="assets/event_schedule.png" alt="Generated schedule with tasks and budgets"/> | <img src="assets/database.png" alt="Answer to a question about stored events"/> |

**Figure 2.** One output from each agent.

## Quick start

Requirements: Python 3.11+, an OpenAI API key, and a MySQL or MariaDB database.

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

Or with Docker:

```bash
docker build -t event-planning-multi-agents .
docker run --env-file .env -p 8000:8000 event-planning-multi-agents
```

`GET /healthcheck` confirms the service is up.

Plans and `/try` details are saved per `conversation_id` in SQLite, so they survive a restart. The file is `app-data/state.sqlite` unless `PLANZ_STATE_DB` points elsewhere; with Docker, mount `app-data` as a volume (as in `docker-compose.yml`). If SQLite cannot open, the service logs an error and falls back to memory.

## Reliability rules

The LLM drafts; plain code checks anything that involves numbers or state.

- **Amounts and durations** such as `15tr`, `1tr5`, `2.000.000d`, `800k`, `15-20tr`, `8 gio` and `1h30` are read by `utils/vn_parsing.py`. Totals are recomputed in code, and a cell that cannot be read is listed in `Notes` instead of failing the request.
- **Budget**: the user's budget is never replaced. The model may add an estimate as advice, and `/schedule` returns a `Budget check` (planned total, difference, `within_budget` / `over_budget`) computed in code. A range budget is checked against its upper bound.
- **Edits** are typed `update`, `insert` or `delete` operations on numbered rows. `insert` at `-1` appends a task. The header and Total rows are protected. Editing a conversation with no saved plan returns HTTP 409.
- **Multi-turn intake**: `/try` merges each turn into the details from earlier turns of the same `conversation_id`.
- **Tone**: funerals, death anniversaries (dam gio) and similar topics are detected in code, with or without diacritics, and get a calm, respectful prompt instead of the default witty one.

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

Request formats for every endpoint are in `modules/routers/models.py`.

## Tests

`tests/failure_set.json` collects inputs that broke or misled earlier versions: Vietnamese amounts, effort strings, edits, budget checks, mourning topics, and multi-turn intake. Add a case for every new bug.

```bash
pytest tests                                    # deterministic cases, no API key, under a second
PLANZ_LIVE_EVAL=1 pytest -m live tests          # live cases against the real agents (needs OPENAI_API_KEY)
```

The live cases check invariants (three tables, totals that match their rows, the user's budget kept, one row fewer after a delete, details kept across turns), not exact wording. `PLANZ_EVAL_MODEL` picks the model (default `gpt-4o-mini`).

## Project structure

```
app.py                    # FastAPI entry point
modules/
  routers/                # chat_router (/chat, /report), trial_router (other endpoints), models
  services/
    graphs/               # event_suggestion, event_schedule, event_database agents
    tools/                # budget_category, dependency, task_description, weekly_reporter
    chain/                # summary chains
    common.py             # shared helpers, few-shot example merging
    schedule_ops.py       # totals, typed edits and the budget check, in plain code
    state_store.py        # SQLite checkpointer and /try intake store
utils/                    # config.yml, settings, vn_parsing (amounts, durations, sensitive topics)
tests/                    # failure set, deterministic tests, opt-in live eval
```
