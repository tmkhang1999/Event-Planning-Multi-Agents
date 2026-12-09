# PlanZ AI backend

**Agents that plan events and answer questions about them, in Vietnamese and English.**

This is the AI backend of [PlanZ](https://www.planz.ai/en/), built by [Khang Tran](https://tmkhang1999.github.io) at Vitex Software with LangGraph and FastAPI. It suggests events from a short brief, writes schedules with budgets, and answers questions about a stored event through text-to-SQL.

## Why it exists

Event agencies track hundreds of tasks, payments and people per event. The people who ask about them type short, mixed-language messages such as "viec cua c tuan sau con gi?" ("what do I still have next week?"). Free text-to-SQL breaks on these. The model guesses whose tasks "c" means, drops filters from the turn before, or writes SQL that reads other projects.

V2 moves every decision that code can make out of the model. Code finds what the message points to and checks the SQL. Code also checks the rows before they become an answer. The model only decides what to do and writes the words.

## How `/chat` answers a question

<img src="assets/chat-pipeline.svg" width="100%" alt="Pipeline of /chat: a message goes through grounding in code, then one model call picks a query spec, model-written SQL, a question back or a plain reply. Model SQL passes a guard; the query runs on project-scoped views and the rows are checked before the answer."/>

**Figure 1.** One chat turn. Grounding and the guard are plain code; the action step is the only model call that decides.

- **Grounding** looks up names, titles, dates and amounts from the message in this event's data. When two people share a first name, it lists both.
- **The action step** sees the message, the last turns and the previous query, and returns one of four moves. Most questions become a typed spec that code turns into SQL.
- **The guard** checks SQL the model writes. It allows one `SELECT` and runs it on views limited to this project. A failed query goes back to the model with the reason, up to 3 times.
- **Checks** run before the answer. A small question settles whose rows "my tasks" means. A name that returns no rows gets the closest real name. A cut list states its real total.

## Results

<img src="assets/chat-accuracy.svg" width="100%" alt="Bar chart of /chat answers graded right on 250 development messages: v1 20%, query builder 37%, action step on gpt-4o-mini 52%, on gpt-6-luna 79%, after fixes 82%, with grounding and checks 89%."/>

**Figure 2.** Share of answers graded right on the development set, by stage. The set was used for tuning and the graders changed between stages, so read neighbouring bars, not the two ends.

On a new event the code had never been tuned on (360 messages, one run on 2026-12-08), the chat answered 80% right and stated 9% of answers wrong as fact. One message costs about 0.001 USD on gpt-6-luna. Every measured number, with how it was graded, is in [docs/results.md](docs/results.md).

## Other agents

| Agent | What it does | Endpoint |
|---|---|---|
| Event Suggester | Reads a brief, extracts budget, guests and theme, asks for what is missing | `/try` |
| Event Planner | Writes tasks for before, during and after the event; code checks amounts, dates and budget | `/schedule` |
| Template planner | Builds a plan from a reviewed template with real dates and payment dates, no model | `/templates`, `/events` |
| Command bar | Turns "da coc nha hang 10tr" into a change the user confirms | `/events/{id}/commands` |
| Tools | Budget categories, task dependencies, task descriptions, weekly reports | `/budget_category`, `/dependency`, `/description`, `/report` |

## Quick start

Requirements: Python 3.11+, an OpenAI API key or a local OpenAI-compatible model, and MySQL or MariaDB. Put the keys and database settings in `.env` (the list is in [docs/setup.md](docs/setup.md)), then:

```bash
pip install -r requirements.txt
python app.py
```

Run the tests (no API key needed, under a minute):

```bash
python -m pytest -q tests
```

## Repository

```
app.py, modules/, utils/, templates/   the service
tests/                                 unit tests, no network
evals/                                 chat eval sets, saved runs and grading tools
docs/                                  everything that does not fit here
scripts/                               Docker build
```

| Doc | What it covers |
|---|---|
| [setup.md](docs/setup.md) | Install, environment variables, local models, deployment |
| [architecture.md](docs/architecture.md) | Reliability rules, templates, command bar, project structure |
| [api.md](docs/api.md) | Authentication, endpoints, example requests, traces |
| [evaluation.md](docs/evaluation.md) | Tests, the chat eval sets and how answers are graded |
| [progress.md](docs/progress.md) | What changed from V1 to V2 and what each change measured |
| [results.md](docs/results.md) | Every number for reports: accuracy, cost, speed, dropped experiments |

## Versions

| Version | Where | What |
|---|---|---|
| V1 | tag `v1` | The 2023-2025 production backend on gpt-4o-mini, with no tests |
| V2 | `main`, tag `v2` | Checks in code, the action-step chat, evals and graded results |
| V3 | branch `v3` | Next work |

The production PlanZ system is not open source. This repository is its AI backend.
