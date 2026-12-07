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

### Chat harness: grounding, checks, held-out set (branch `chat-quality`)

Goal: stop fixing one failed message at a time. The causes behind the misses were mapped first (the model sees only part of the data, the query spec has gaps, decision rules live in prompt text, nothing checks a result after it runs, and the eval was the same 250 messages the prompt was tuned on), and each got a general piece of code.

- **Grounding** (`grounding.py`): code looks up the message's words in the event's own data (people, titles, dates, amounts) and adds what it finds to the prompt. One-word matches are labelled, one-letter words never match, and a name or amount that several rows share is settled by the earlier turn. "Task or expense" for the same title is read from the money words of the message, so the model does not ask back for it.
- **Checks with a bounded repair** (`checks.py`): after the model decides, code compares the action and the spec with the message; each finding is one line the model sees before it decides again (at most two spec revisions, one decision revision). `FIELD_CUES` is the coverage table of the spec: words with a fixed meaning and the field they must fill; a test keeps it equal to the spec's fields. A message with no content ("???", "da vang") that is still treated as a data question after the finding gets a fixed line from code. A failed revision call keeps the first result (one run lost a turn to this before the guard).
- **Numbers from code**: counts and sums of a result are computed in code and the answer copies them.
- **Rules that did not pay were dropped**, each after a dry run on the judged dev logs: "a message that names nothing continues the previous turn" (fired on 4 right questions back for 1 wrong), "a spec with no filter although the words name an item" (2 right, 0 wrong), "a reply although a task matches" (10 right). They are noted in the code.
- **Ask or answer** (product rule: reliable, fast, comfortable): when a message has more than one reading, code decides. The earlier turn settles it: answer, and the reply opens with the reading taken. A few candidates and a short answer (a first name up to 3 people share with up to 10 rows together): answer for each. Otherwise one short question that names the options with their sizes. A reading is never taken without being shown.
- **Language of the reply**: Vietnamese typed without accents was read as English when it had "the", "a" or "to" ("10tr la coc hay thanh toan het r a"), and the reply was then written in English. `detect_language` now counts everyday chat words and treats those short words as English only next to a clearly English word. Right on unaccented Vietnamese: dev 31 of 69 before, 65 after (0 read as English, was 11); held-out, not tuned on, 14 of 33 before, 30 after. English messages unchanged (dev 25 of 25, held-out 16 of 18).
- **A prompt line that moved decisions**: an asker with no task is described as "a team member not on any task", and the model once answered "???" with "which member has no task?". Rewording the line changed the first action on 4 of 78 first messages with nothing else different (two questions back on ambiguous messages became confident answers), so the wording was put back and the small-talk check in code covers the case. Lesson kept: a wording change in the prompt is not a safe fix; it needs the same two-run measurement as code.
- **Eval**: every `/chat` result has a `trace`, and `e2e_real.py summary` scores the decision, the rows and the answer apart. `tests/realistic/heldout/` is a second event (company year-end party, 120 messages) written and keyed in ChatGPT and never used for tuning; `paraphrases.jsonl` rewords 30 dev messages.

Results on gpt-6-luna (graded by Claude with the same rubric as before; held-out graded blind to the version):

| Set | Before | Harness | Harness + ask-or-answer rule | Final code |
|---|---|---|---|---|
| Dev, 250 messages (tuned on) | 82% (205) | 89% (223 and 224 in two runs) | 88% (218 and 221) | 89% (223) |
| Held-out, 120 messages (never tuned on) | 60% (72) | 68% (81) | 69% (83) | 68% (81) |
| Dev decision stage (right kind of reply) | not traced (94% with grounding only) | 98% | 97% and 98% | not rescored |
| 30 reworded dev messages | - | 70% (21), their originals 83% (25) | not rerun | not rerun |

- The gain is the same size on the set the code never saw (+7.5 points) as on the dev set (+7.4), so it is not fitted to the dev messages. On the held-out set 20 messages became right and 11 became wrong; with one run per version this is a likely gain, not a proven one (two dev runs of the same code differ on 15 of 250 messages).
- The 22-point gap between the two sets was there before this branch. The held-out event is larger (250 tasks, 18 people) and the action prompt's rules and examples grew from the dev event.
- Rewording costs about 13 points: 5 of 30 answers were right for the original wording in both runs and wrong for the reworded one.
- Held-out by path: builder 53/76, question back 10/21 (9 of them on messages that only accept an answer), reply 15/17, text-to-SQL 3/6.
- The ask-or-answer column is within run-to-run noise of the one before it. Where the rule acted, the trace shows no loss: on dev 3 questions back became answers with their reading shown and 1 shared name was answered for each person, all graded right; on the held-out set 1 shared name went from wrong to right and 1 follow-up was answered but still wrong. The runs in that column also had the reworded asker line (now put back), which accounts for 2 of the 3 ambiguous dev messages lost; the same answer was also graded right in one round and partial in the next once, so single-message differences between grading rounds are not evidence.
- Final code (asker line put back, language fix): one dev run and one held-out run, in the last column. Both are within run-to-run noise of the columns before, so the two late changes cost nothing. Held-out by path: builder 55/75, question back 8/21, reply 14/16, text-to-SQL 4/8. A network drop failed 72 dev messages of that run; the 74 messages of their sessions were run again and merged.
- Held-out hygiene: to decide on the follow-up rule, counts of held-out questions back were read by category (first turn or follow-up, what grounding found, grade), not the messages. The set is slightly less clean for it.
- API cost of all runs for this branch: about 2.2 USD (a 250-message run costs 0.18 USD, a 120-message run 0.11 USD).

#### Second dev event and the map of what users ask (2026-12-07)

The harness scored 89% on the event it was tuned on and 68% on a new one, so its own rules were fitted to one event. Two things were done before changing more code.

- **Second dev event** (`tests/realistic/dev2/`): a tech conference with 257 tasks and 119 messages. It may be read freely, unlike the held-out set. Baseline on the final code, two runs: 86 and 85 of 119 right (72%), builder 60/86, question back 2/8, reply 17/17, text-to-SQL 7/8. It shows the same gap as the held-out set, so it can stand in for it when looking for causes.
- **A map of what users ask** (`tests/realistic/behaviour_labels.json`): all 489 messages of the three sets were labelled by Claude with one codebook (intent, entity, whose rows, time, role of the turn, ambiguity, whether the answer is in free text). Every message fits a leaf; none needed "other". For the held-out set only the counts per leaf were read.

Share of messages and share right per leaf (unseen = dev2 and held-out together, 239 messages; overall 70% right, and 16% wrong while stated as fact):

| Leaf | Share | Dev right | Unseen right |
|---|---|---|---|
| A stored field of one item (deadline, owner, amount) | 16% | 91% | 89% |
| A fact in a task's notes | 15% | 92% | 58% |
| A yes/no check on one item | 7% | 95% | 73% |
| A list by filters | 20% | 81% | 58% |
| One number (count, total, percent) | 10% | 87% | 69% |
| A ranking or a breakdown | 4% | 86% | 4 of 4 |
| A comparison or a calculation | 5% | 86% | 86% |
| Small talk | 6% | 100% | 100% |
| A request to change data | 4% | 100% | 71% |
| Something the app does not store | 4% | 78% | 62% |
| A word with two meanings | 3% | 2 of 2 | 50% |
| Unclear whose rows are meant | 2% | 6 of 6 | 40% |
| A first name several people share | 2% | 4 of 4 | 7 of 7 |
| Overview, advice, missing referent, vague | 3% | few | almost untested |

- Two leaves hold more than half of the misses on unseen events: facts in notes and lists by filters.
- By whose rows: the asker's own 59%, a named person 82%, a role or a group 28% (9 messages).
- By turn: the first message of a session 58%, later messages that stand alone 83%.
- Causes found on dev2: the task holding the fact is not found when its words differ from the question's, often across languages (about 10 of 39 unstable messages); the "my tasks" guard is a closed word list (0 of 24 own-task questions lost on dev, 9 of 19 on dev2); asking back or answering one reading without saying so (about 13); limits of the query builder (about 5).
- Offline, the task the reference answer comes from is among the ten nearest by meaning or by words for 43 of 47 note questions; word match alone finds 32.
- The shares come from messages ChatGPT wrote in persona, so the shape of the tree is firmer than the share of each leaf.

Code changed the same day, covered by the offline tests but not measured end to end yet:

- a list cut at the 50-row cap now carries the real total (and the summed amount for expenses), counted by code; the answer said "there are 50" for 127 tasks;
- a filter the subject's query does not read is reported to the model instead of dropped (`query_builder.FILTERS_READ`); words given for a budget or a milestone are read as its name, and no match lists the known names;
- the trace keeps the spec as the model wrote it (`spec_model`) and whether code dropped a "me" filter;
- lookup by meaning (`semantic.py`): embeddings of each task's title and notes, cached per project, three nearest shown to the action step; `PLANZ_CHAT_SEMANTIC=0` turns it off.

Measured and not adopted: sending specs with an `unsupported` note to text-to-SQL (2 to 4 messages per set, half already right).

### Backend hardening (branch `claude/backend-hardening-fbf9e0`)

Everything outside the chat graph; no model was called to build or test it. Offline suite: 958 -> 1061 passed.

- **Auth, off by default** (`auth.py`): an HS256 JWT with `project_id`, `user_id`, `workspace_id` and an expiry, checked against the ids of the request. `PLANZ_AUTH_MODE` is `off`, `warn` (log, let through) or `enforce` (401/403); a typo counts as `enforce`. Applied to `/chat`, `/report`, `/chat/feedback`, the planner routes, the plan router and share-link management; guest pages `/s/{token}` stay open. CORS origins come from `PLANZ_CORS_ORIGINS` (unset: any origin, as before). Off because the system that will call the API, and whether it can sign tokens, is not decided.
- **Limits** (`limits.py`): maximum lengths on every text field, a cap on `/description` tasks (it ran one model call per task with no bound), 60 requests a minute per caller on the routes that call a model, and a 300 s deadline answered with 504. `/report` now accepts only digits as `project_id`: the weekly report wrote the id into its SQL text as sent.
- **Start-up** (`common.py`): the FAISS example indexes are built on first use; importing the agents no longer calls the embedding model (about seven calls before, and a dead key took a router down). A failed build means a prompt without examples, a logged reason and a retry five minutes later. Embedding calls have a 30 s timeout.
- **Cost and feedback** (`llm.py`, `trace_store.py`): a callback on every chat model adds tokens and an estimated cost (`PLANZ_LLM_PRICES`) to the trace span it runs in, with no change to any graph file; `GET /traces/usage` sums them. `/chat` returns a `trace_id`, `POST /chat/feedback` stores a thumbs up or down, and traces older than 90 days are deleted.
- **Deploy**: the image installs `requirements-lock.txt` like CI, the compose health check runs on Python (the slim image has no `curl`), the image tag must be named (`PLANZ_IMAGE_TAG`), `sql_agent.log` goes to the mounted log directory, and the MySQL pool pings and recycles its connections.

Not verified: the image was not built (no Docker daemon on the dev machine), and `enforce` has not met a real caller.

## What's next

Ordered by urgency. gpt-4o-mini shuts down on 2027-01-14.

1. **Chat on a new event** (dev 89%, unseen events 70%): give every leaf of the map above its own handler, and measure each stage offline before any paid end-to-end run.
   - stage eval (`tests/realistic/stage_eval.py`): the action step against the leaf labels and gold specs, the search against the reference task, the builder against the reference rows; answers of the model are cached so an unchanged stage costs nothing;
   - find then read, for one-item questions (38% of messages): search by words and by meaning, give the ten nearest items with their notes to the answer step, and require the answer to name its source item;
   - whose rows: a required field of the spec with the words of the message that say so, checked by code, in place of the word list; filters by role or group;
   - unclear messages: the model lists up to two readings, code runs them and answers when they agree or are small, asks otherwise;
   - outside reading data: a table of what the app stores and can do, replies chosen by code; a short overview and advice from the data (product decision 2026-12-07: advice is wanted); about 30 test messages for the untested leaves;
   - two end-to-end runs only (after the third and the last item), spend cap 1.5 USD; a change is kept when unseen events gain 5 points or more and no leaf of 10+ messages loses over 10;
   - target: about 85% right and under 6% wrong-but-stated-as-fact on unseen events; 95% as "right or safe" (right, asks back, or says it did not find it).
2. **Backend, in parallel with the chat work** (no API cost):
   - roles are read from every project (`query_builder.project_values`, `grounding.build_index`): filter by project;
   - chat history is keyed by `conversation_id` alone: store and filter by project and user;
   - about 15 database round trips per chat message with no cache;
   - auth is built but off: decide which system calls the API and signs the tokens, run `PLANZ_AUTH_MODE=warn` against it, then `enforce`; conversations (`/try`, `/schedule`, chat history) are not yet tied to the token's user;
   - build the image once from the lock file and set real prices in `PLANZ_LLM_PRICES`;
   - the model calls of `/description`, `/dependency` and `/budget_category` run outside any trace span, so their tokens are not counted.
3. **Budget:** gpt-5.4-nano still leaves real costs at 0 (Tet party: its pricing round priced none of the 14 tasks at 0) and overestimates minimum budgets. Luna, the default, does neither; keep nano off the planner unless this is fixed.
4. **Writing quality:** finish `tests/plan_quality` (judge vs hand scores) and commit it.
5. **Eval upkeep:**
   - audit the 17 doubtful references in the realistic set;
   - measure Luna prompt caching;
   - extend the chat database cases.
6. **Housekeeping:**
   - fix the venv mismatch (langchain-community 0.0.38 with langchain-core 0.3.0; CI works around it with `--no-deps`);
   - replace the deprecated `LLMChain` / `Chain.run` in `event_planner.py`;
   - possibly add GitLab CI.
