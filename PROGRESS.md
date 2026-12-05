# Progress

Where the PlanZ AI backend came from, what changed in the 2026 rework, and what is left. The README covers how to install and run it; this file covers the history and the plan.

Last updated: 2026-12-05.

## v1 legacy (2023-11 to 2025-04)

The first backend PlanZ ran in production, built with LangChain/LangGraph and FastAPI.

- **Agents:** Event Suggester (`/try`), Event Planner (`/schedule`), Event Database text-to-SQL (`/chat`), plus small tools for budget categories, task dependencies, task descriptions and weekly reports.
- **Model:** gpt-4o-mini everywhere, with few-shot examples per agent.
- **Reliability:** LangSmith tracing, structured outputs and retries cut agent failures from about 15% to about 5% (estimated from monitoring).
- **Known weaknesses:**
  - Budgets and amounts were left to the model. It misread Vietnamese amounts ("1tr5 moi mam, 5 mam" read as 1.5tr), left many tasks at 0, and wrote totals that did not match the rows.
  - Language was guessed by the model, so an English request could get a Vietnamese plan.
  - `/chat` wrote free SQL with no guard. It crashed on a numeric project id and often returned empty answers.
  - There were no tests or evals, so changes could not be measured.

## 2026 rework (2026-11-30 to now)

### Docs (PR #1, merged 2026-12-01)

- Rewrote the README in plain words with an animated figure of the agents.

### v2: checks in code (PR #2, merged 2026-12-04)

- **Plans:** code now checks the amounts, budget, totals and edits, persists plans, and merges `/try` turns. Over-budget plans get revised against a budget floor. Plans far under budget get flagged, and the model gets one round to price them.
- **Language:** the plan's language is decided in code and passed to the model.
- **Schedules:** code checks each schedule (deadlines parse, order, totals) and sends failures back to the model.
- **New features:**
  - template planner with solar and lunar dates (no LLM);
  - command bar for confirmed writes and typed questions;
  - event sharing without an account, reminders sent once, previews of date shifts.
- **Robustness:**
  - the API starts even when OpenAI or MySQL is down;
  - every model is built in one place (`modules/services/llm.py`), so agents can run on a local server (Ollama);
  - when OpenAI fails, it falls back to a local model;
  - models are routed by role.
- **Chat:**
  - code checks the model-written SQL (including an OR hole in the guard);
  - fixed queries answer common questions;
  - real names are looked up behind 0-row answers;
  - a SQL gold set was added.
- **Traces:** every model step is recorded with its checks and the user's outcome.

### Chat action flow on gpt-6-luna (branch `decision-router`, PR #3, open)

- **Action flow:** `/chat` runs one ChatAction step per turn over structured state. It tries the query builder first, then falls back to text-to-SQL. The SQL prompt now carries the DB calendar and rules for budgets and expenses. Code takes the SQL out of prose or code fences, and retries a named task by its title alone.
- **Realistic eval** in `tests/realistic/`: 250 messages over 5 chats with references, graded by row matching plus hand grading.

| /chat model | Right | Notes |
|---|---|---|
| gpt-4o-mini | 52% | 27 empty-reply fallbacks; text-to-SQL 16% |
| gpt-6-luna | 79% | out of scope 100%, text-to-SQL 58%, median 2.7s, cheaper |

- `/chat` now defaults to gpt-6-luna (`PLANZ_CHAT_MODEL`). gpt-6 models always get `reasoning_effort=none`, because chat completions refuses function tools otherwise.
- **CI:** GitHub Actions runs the tests on Python 3.11 from `requirements-lock.txt` (847 passed, 89 skipped).

### Planning agents and command bar on gpt-6-luna (branch `luna-planning`)

- `TrialConversationChain` defaults to gpt-6-luna (`PLANZ_PLAN_MODEL`). This covers the suggester, planner, budget categorizer, dependency detector and description generator.
- Measured on the 6 plan-quality cases against the saved gpt-4o-mini plans:
  - Luna read every budget right and kept the user's language;
  - it wrote specific, ordered tasks;
  - it passed all 5 live failure-set checks;
  - about 10s and $0.0007 per plan.
- The command bar's LLM fallback defaults to gpt-6-luna (`PLANZ_MODEL`). On 12 typed updates the rules miss, Luna got 11 right and gpt-4o-mini 3: gpt-4o-mini asked back without need or wrote ops that fail validation (`tests/realistic/command_bar_eval.py`).
- Nothing in the app defaults to gpt-4o-mini any more.

### Chat fixes (branch `chat-fixes`)

- Code drops a "me" filter (or the asker's own name) unless the message or the previous one says the asker means their own tasks ("viec cua em", "minh co phai...", "my tasks"). "cho a so task..." means "show me", not "my tasks".
- The action prompt lists each milestone's date and reads a day without a month as the next such day, so "hom 18 voi 19" and "ngay cuoi" no longer get a question back.
- The SQL prompt filters on `deleted` only in tables that have it (budgets and expenses do not).
- Realistic eval on gpt-6-luna: 79% to 82% right (hard 67% to 72%, follow-ups 72% to 80%), about $0.15 per run.

### Plan language and subtotal rows (branch `step-language`)

- Budget and schedule check messages follow the plan's language (`modules/services/check_messages.py`): Vietnamese with diacritics, or English. Before, Vietnamese summaries quoted "Planned total is within the budget" and English plans got "Lich da qua kiem tra" in their notes. Callers that pass no language keep the old text.
- Rows like "Before-event total" or "Grand total" that the model writes among the tasks no longer count toward the total and are removed by the code fixes. One such plan read 55,550 EUR against a 40,000 budget and was offered "Grand total" as a cut.
- Dates now read "dau/giua/cuoi thang 2" and "early/mid/end of February" as the 1st, the 15th or the month's last day (lunar months too, so "cuoi thang chap" is the day before Tet). An exact date in the same text wins. This fixed Luna's one command bar miss ("cuoi thang 2").

### Budget checks (branch `budget-checks`)

- **No reserve:** a plan that leaves under 3% of the budget gets a note to keep 5-10% aside, and the planner prompt asks for that margin. Luna had planned exactly 100% in 4 of 6 cases; after the change 4 of 6 kept a margin.
- **Small budget:** the planner gives a rough minimum for the event, and code adds a note when the budget is under 80% of it. The plan still fits the user's budget. Luna flagged only the 3000 EUR Tet party; gpt-5.4-nano flagged 5 of 6 with inflated estimates (1.2 billion VND for a 350M wedding), so the note depends on the model.
- **Lump sums:** when half the tasks are at 0 and one row holds half the money, the plan is flagged even if its total fits, and the pricing round may move money from that row onto the tasks it covered. Many tasks at 0 alone is not flagged: meetings and confirmations cost nothing.
- Table cells the model writes as numbers are read as text (one int effort failed a whole gpt-5.4-nano plan), and repeated notes are shown once.

### Chat: shared names and the "me" check on SQL (branch `chat-errors`)

- When two people share the first name the user wrote, code cuts the model's pick back to that name, so the builder asks which one ("Minh xong viec chua b"). The model's pick stays when the user gave the full name, answered "which Minh" in the last turn, or said something else that tells them apart; the model quotes those words and code checks they are in the message or the recent conversation ("Minh ben chup anh").
- Model-written SQL that keeps only the asker's rows, when the message did not ask about their own tasks, gets one more try from the raw message ("Dem giup c..." = "count for me").
- Realistic eval on gpt-6-luna: 82% (205/250), the same as before. Ambiguous questions went from 58% to 68%. The run had two misses from the first version of the name check ("Minh ben chup anh" asked back); the quoted-words rule fixed them in a rerun of those sessions. The other changes either way were the model answering the same message differently between runs.

## What's next

Ordered by urgency. gpt-4o-mini shuts down on 2027-01-14.

1. **Fix the remaining Luna chat errors** (82% now, target about 85%):
   - run-to-run noise is about 2-3 points, so one run cannot show a 1-2 point gain; average two runs or compare per message;
   - text-to-SQL is right on only 60% (percentages, "created in" dates, date ranges up to a milestone);
   - deleted tasks: the app answers "not available" ("how many tasks were deleted", "is the band task still there");
   - questions the builder cannot express ("who has no done task", "tasks on the same day") get a wrong count;
   - amounts asked through a task ("vest may het bao nhieu") look in tasks, not expenses.
2. **Budget:** gpt-5.4-nano still leaves real costs at 0 (Tet party: its pricing round priced none of the 14 tasks at 0) and overestimates minimum budgets. Luna, the default, does neither; keep nano off the planner unless this is fixed.
3. **Writing quality:** finish `tests/plan_quality` (judge vs hand scores) and commit it.
4. **Eval upkeep:**
   - audit the 17 doubtful references in the realistic set;
   - measure Luna prompt caching;
   - extend the chat database cases.
5. **Housekeeping:**
   - fix the venv mismatch (langchain-community 0.0.38 with langchain-core 0.3.0; CI works around it with `--no-deps`);
   - replace the deprecated `LLMChain` / `Chain.run` in `event_planner.py`;
   - possibly add GitLab CI.
