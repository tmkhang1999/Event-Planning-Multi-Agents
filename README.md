<div align="center">

# PlanAsk: a text-to-SQL agent for event plans

Answers questions about an event's tasks, people and budget from short Vietnamese or English chat messages, through text-to-SQL.

**[Khang Tran](https://tmkhang1999.github.io)** &middot; Vitex Software, 2023-2026 &middot; built on the AI backend of [PlanZ](https://www.planz.ai/en/)

[![Results](https://img.shields.io/badge/Results-docs-A34730.svg)](docs/results.md)
[![Progress](https://img.shields.io/badge/V1%20to%20V2-progress-A34730.svg)](docs/progress.md)
[![V1](https://img.shields.io/badge/V1-branch-292724.svg)](https://github.com/tmkhang1999/PlanAsk/tree/v1)
[![PlanZ](https://img.shields.io/badge/App-planz.ai-292724.svg)](https://www.planz.ai/en/)

<img src="assets/chat-demo-en.svg" width="100%" alt="Two English chats with PlanAsk. Left: a production lead asks what he has due next week; it separates the 1 task he leads from the 2 he helps on, keeps that filter in the follow-up, and names who else is on one task. Right: it reads rehearsal and soundcheck times from task notes, and asks which of two people named Tuan is meant."/>

</div>

**Figure 1.** Two real conversations from the held-out run, in English. On the left, "helping with but not actually owning" becomes a role filter that the follow-up keeps. On the right, times come from task notes, and two people named Tuan get a question back instead of a guess.

> **This branch (`main`) is V2.** V1, the AI backend PlanZ ran in production in 2023-2025, is kept on the [`v1` branch](https://github.com/tmkhang1999/PlanAsk/tree/v1); compare them with [v1...main](https://github.com/tmkhang1999/PlanAsk/compare/v1...main) or read [what changed](docs/progress.md).

## In short

| | |
|:--|:--|
| **Problem** | Event teams ask in shorthand ("con bn cv tre ma chua co pic"), and free text-to-SQL misreads whose tasks they mean, drops filters between turns, or reads other projects. |
| **Goal** | Answer right on events the code was never tuned on, and ask back instead of guessing when a message has more than one reading. |
| **Idea** | Let code do everything it can (find names and dates, build and guard the SQL, check the rows) and keep the model for deciding what to do and writing the reply. |
| **Result** | **89%** right on the 250-message development set (V1: 20%), **80%** on a new event in one run, about **0.001 USD** per message on gpt-6-luna. |

## How it works

<img src="assets/chat-pipeline.svg" width="100%" alt="Pipeline of /chat: a message goes through grounding in code, then one model call picks a query spec, model-written SQL, a question back or a plain reply. Model SQL passes a guard; the query runs on project-scoped views and the rows are checked before the answer."/>

**Figure 2.** One chat turn. Grounding and the guard are plain code. The action step is the only model call that decides.

1. **Grounding.** Code looks up the names, titles, dates and amounts in the message in this event's data. When two people share a first name, it lists both.
2. **Action step.** One model call sees the message, the last turns and the previous query. It returns a typed query spec, free SQL, a question back or a plain reply. Code turns most specs into SQL itself.
3. **Guard.** SQL the model writes must be one `SELECT` and runs on views limited to this project. A failed query goes back to the model with the reason, up to 3 times.
4. **Checks.** A small extra question settles whose rows "my tasks" means. An empty result on a name retries with the closest real name. A cut list states its real total.

## Results

<img src="assets/chat-accuracy.svg" width="100%" alt="Bar chart of /chat answers graded right on 250 development messages: v1 20%, query builder 37%, action step on gpt-4o-mini 52%, on gpt-6-luna 79%, after fixes 82%, with grounding and checks 89%."/>

**Figure 3.** Share of answers graded right on the development set, by stage. The set was used for tuning and the graders changed between stages, so compare neighbouring bars.

- **The new event is the honest number.** A 360-message event built after tuning scored 80% right with 9% stated wrong as fact (one run, 2026-12-08).
- **Most of the gain came from structure, not the model.** On the same model, replacing three chained prompts with one action step took the dev set from 37% to 52%. Grounding and the checks then added 7 points on gpt-6-luna.
- **Answers were graded blind.** In the last round, two reviewers who could see the event data graded every answer. They agreed on all eight rubric fields for 538 of 578 answers.

<img src="assets/chat-demo-vi.svg" width="100%" alt="Two Vietnamese chats. Left: asked what Linh still has open, the assistant asks which of two Linhs is meant, then states its reading and lists 2 tasks for the Linh in HR due by next week. Right: a manager types shorthand without accents; it lists 26 overdue tasks, names Tuan Le Anh as having the most (6), says no late task lacks an owner, and declines to send reminders."/>

**Figure 4.** The same run in Vietnamese, as users type it. Left: two people named Linh; the user narrows it to "the Linh in HR", and the answer opens with the reading it took. Right: shorthand without accents ("cv" is tasks, "pic" is the owner), ending with a request to send reminders that the read-only chat declines.

<img src="assets/chat-options.svg" width="100%" alt="Two chats with tappable options. Left: to 'any news?', the chat asks which part of the event to check and offers three options with a figure each: how the event is going (121 of 248 tasks done, 31 overdue), budget and spending (72.5% spent), upcoming deadlines (33 due in 7 days). Right: to a Vietnamese question about Minh, it asks which of two people named Minh is meant and offers both, each with their role."/>

**Figure 5.** Options the user taps instead of typing, from saved runs. Options always come from code (people who share a name, parts of the event with data), never from the model; a tap sends the option's key, so the model does not have to read a second typed reply. In a scripted test with a real model, all 6 shared-name questions came with options and all 5 picks were answered with the right figure. Clients that send no `accept_options` get the same question as a numbered list.

## Planning agents

The same rule covers `/try` (suggest an event from a brief) and `/schedule` (write tasks with a budget): the model drafts, and code checks anything with numbers or dates.

<img src="assets/planning-flow.svg" width="100%" alt="Two lanes. /try: brief, classify (model), extract details (model), intake check (code), suggest options (model), reply; general questions get a plain reply. /schedule: event brief, budget advice (model), write schedule (model), check schedule (code), fit budget (code), sum up (model); the two code checks send what they cannot fix back to the model, up to 2 rounds each."/>

**Figure 6.** The two planning flows. Peach steps are model calls and lilac steps are plain code; the dashed lines are the revise rounds. The user's own budget always wins over the model's advice.

| | V1 | V2 |
|:--|:--|:--|
| "1tr5 moi mam, 5 mam" (1.5M per table, 5 tables) | Read as 1.5M | Code reads 7.5M and recomputes the totals |
| A plan using a small share of the budget | Many tasks left at 0 | Flagged; one model round to price them (an offsite went from 1,150 to 7,950 of 15,000 USD) |
| An English request | Could get a Vietnamese plan | Code picks the plan's language |

Schedules are also checked for unreadable deadlines, duplicates and tasks already due; what code cannot fix goes back to the model. Details are in [docs/architecture.md](docs/architecture.md).

## Limitations

- **Below target on new events.** 80% right and 9% wrong stated as fact, against targets of 85% and under 6%.
- **Held-out is no longer unseen.** Its failures were read and fixed from 2026-12-07, so its 88-91% are tuning numbers.
- **Mixed Vietnamese and English is the weakest slice.** 7 of 13 right on held-out in the last graded run.
- **Planning agents have a small eval.** They are covered by unit tests and 6 plan-quality cases, not a graded set like `/chat`.
- **LLM graders.** All grading was done by LLMs (gpt-5.4, then Claude, then ChatGPT), with no human-labelled answer key for the full sets.

## Next

V3 will start on its own branch from `main`: a fresh unseen event for each measured change, lists (the largest group of misses), and unclear questions on the query path. The ordered list is in [docs/results.md](docs/results.md#whats-next).

## Use it

Requirements: Python 3.11+, an OpenAI API key or a local OpenAI-compatible model, and MySQL or MariaDB. Put the keys and database settings in `.env` (list in [docs/setup.md](docs/setup.md)), then:

```bash
pip install -r requirements.txt
python app.py
```

Unit tests need no API key and run in under a minute:

```bash
python -m pytest -q tests
```

<details>
<summary><b>Other agents</b></summary>

| Agent | What it does | Endpoint |
|---|---|---|
| Event Suggester | Reads a brief, extracts budget, guests and theme, asks for what is missing | `/try` |
| Event Planner | Writes tasks for before, during and after the event; code checks amounts, dates and budget | `/schedule` |
| Template planner | Builds a plan from a reviewed template with real dates and payment dates, no model | `/templates`, `/events` |
| Command bar | Turns "da coc nha hang 10tr" into a change the user confirms | `/events/{id}/commands` |
| Tools | Budget categories, task dependencies, task descriptions, weekly reports | `/budget_category`, `/dependency`, `/description`, `/report` |

</details>

<details>
<summary><b>Repository and docs</b></summary>

```
app.py, modules/, utils/, templates/   the service
tests/                                 unit tests, no network
evals/                                 chat eval sets, saved runs and grading tools
docs/                                  setup, architecture, API, evaluation, progress, results
scripts/                               Docker build
assets/figures/                        scripts that rebuild the README figures
```

| Doc | What it covers |
|---|---|
| [setup.md](docs/setup.md) | Install, environment variables, local models, deployment |
| [architecture.md](docs/architecture.md) | Reliability rules, templates, command bar, project structure |
| [api.md](docs/api.md) | Authentication, endpoints, example requests, traces |
| [evaluation.md](docs/evaluation.md) | Tests, the chat eval sets and how answers are graded |
| [progress.md](docs/progress.md) | What changed from V1 to V2 and what each change measured |
| [results.md](docs/results.md) | Every number for reports: accuracy, cost, speed, dropped experiments |

</details>

<details>
<summary><b>Versions</b></summary>


| Version | Where | What |
|---|---|---|
| V1 | branch [`v1`](https://github.com/tmkhang1999/PlanAsk/tree/v1), tag `v1.0` | The 2023-2025 production backend on gpt-4o-mini, with no tests |
| V2 | `main`, tag `v2.0` | Checks in code, the action-step chat, evals and graded results |

</details>

PlanAsk grew out of the AI backend PlanZ ran in production (V1). The PlanZ app itself is not open source. The demo event and its people are made up for evaluation.
