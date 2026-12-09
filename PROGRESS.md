# Progress

Where the PlanZ AI backend came from, what changed in the 2026 rework, and what is left. The README covers how to install and run it; this file covers the history and the plan.

Last updated: 2026-12-07. Every number a report may need is collected in "Numbers for reports" near the end.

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

### Chat action flow on gpt-6-luna (branch `decision-router`, PR #3, merged 2026-12-05)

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
- API cost of all runs for this branch: about 4.5 USD up to the final gate (a 250-message run costs 0.18 USD, a 120-message run 0.11 USD).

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

#### Stage baselines (2026-12-07)

`tests/realistic/stage_eval.py` scores one stage at a time against `behaviour_labels.json` and `gold_specs.json` (129 list, count and ranking questions of dev and dev2 with the spec that returns the reference rows). Baseline of the committed code, lookup by meaning off; the action step cost 0.18 USD once and is cached.

| Stage | Dev | Dev2 |
|---|---|---|
| Search: the task behind the answer is found by words, or is among the 10 nearest by meaning | 49 of 55 (by words alone 41) | 34 of 35 (by words alone 24) |
| Builder: gold spec in, reference rows out | 71 of 81 | 33 of 33 |
| Action step: right kind of action | 238 of 250 | 103 of 119 |
| Action step: first spec returns the reference rows | 63 of 81 | 24 of 33 |
| "My rows" as the model wrote it: kept / lost / added unasked | 18 / 2 / 14 | 16 / 0 / 5 |
| "My rows" after the word-list guard | 18 / 2 / 5 | 9 / 7 / 1 |

- The model itself almost never misses "my rows" (34 of 36). The word-list guard removes 13 of 19 unasked ones but also 7 of 16 asked ones on dev2: it is the guard that loses them, so it is the part to replace.
- 15 of the 129 questions (12%) cannot be written as a spec: a percentage (6), two people on one task (3), two missing fields at once, leaving one item out, two counts in one message. They belong to text-to-SQL, or the spec needs those fields.
- The 10 builder misses on dev are reference shape (a numeric status column, first and last name in two cells, one row kept on a tie), two references that look wrong (s054-t1, s069-t2) and one builder limit: `order` and `limit` are ignored for grouped expenses.
- Found while writing the gold specs: "overdue" counts a task due today (`deadline <= NOW()`), "my tasks" means assignee or collaborator while most references mean assignee, and a ranking by person adds an "Unassigned" row unless a limit is set.

#### Find then read (2026-12-07)

Questions about one item were answered through a query spec with `text` = words of the title, so a fact kept in the notes of a task titled otherwise was missed (the `lookup_note` leaf: 58% on unseen events). They now have their own action, `lookup`: the model names the thing, code searches by words, by the items shown before and by meaning over every kind of row, and a short answer step reads up to 12 full rows and answers from one, naming it.

| Measure | Dev | Dev2 |
|---|---|---|
| Search finds the task behind the answer, user's words alone | 49 of 55 | 32 of 35 |
| Search with the model's naming of the thing and the items shown before | 53 of 55 | 35 of 35 |
| Action step: right kind of action, before -> after | 238 -> 238 of 250 | 103 -> 100 of 119 |
| Action step: first spec returns the reference rows, before -> after | 63 -> 64 of 81 | 24 -> 23 of 33 |

One end-to-end run on dev2 (`results/dev2-gpt6luna-lookup.json`), 59 of 119 answers graded: the one-item leaves, the not-stored leaf and every answer made by lookup. The two baseline runs are in the first two columns.

| Leaf (dev2) | Messages | Base a | Base b | Lookup |
|---|---|---|---|---|
| lookup_note | 27 | 16 | 15 | 25 |
| lookup_field | 19 | 14 | 13 | 16 |
| check_yesno | 5 | 3 | 4 | 2 |
| not_stored | 6 | 4 | 4 | 5 |
| all graded | 59 | 39 | 38 | 50 |

- 46 of 119 messages went through lookup, 42 of them right (33 in each baseline run); none fell back to text-to-SQL. 13 answers are right that were wrong in both baseline runs, 1 the other way. Wrong answers stated as fact in the graded set: 11 -> 2.
- Lookup took 2 of 29 list questions and no count or ranking question.
- Not measured here: the other 60 messages were not graded. By the code check their rows match the reference on 21 of 42 (23 in baseline a), and questions back rose from 8 to 12, three of them among the five wrong answers above. Both go to the full run after "whose rows" and to the unclear-messages item.
- The grades are by another grader run than the baseline's, so read the table as "clearly better on the notes leaf", not to the point.
- Cost: 0.19 USD for the action step on both sets, 0.11 USD for the dev2 run.

#### Whose rows: what was tried, why it failed, and the fix (2026-12-07)

Goal: replace the list of cue patterns that decides whether "me" in a spec was asked for. Scored on the sessions of dev and dev2 where the user asks about their own rows or the model sets a "me" filter (139 messages, 35 asked after two label fixes). Kept / lost / added unasked, dev + dev2:

| Check | Kept | Lost | Added |
|---|---|---|---|
| Cue patterns (committed code) | 27 | 9 | 6 |
| Model quotes the user's words in a field of the action; code checks the quote | 12 | 21 | 2 |
| Quote next to `person` in the spec, one second look when missing ("quote the words or remove the filter") | 25 | 8 | 2 |
| One small separate question per "me" filter (own / continues the previous question / not own), reasoning off | 34 | 1 | 0 |
| The same question in the chat flow (`_settle_self`), asked as a function tool | 33 | 2 | 1 |
| The same question in the chat flow, asked as a JSON-schema answer (the code now) | 34 | 1 | 0 |

- Cause, read from the traces: the model writes the asker's full name for "em / toi / c" and leaves the quote empty; asked "quote or remove", it removes, also for "tasks involving me". The same model with reasoning off answers the small separate question right 34 times of 35 (0.002 USD for 43 calls). The limit was the flow: evidence asked as one field of a 27-field decision, and a second look worded so that giving in is the easy answer.
- The small question was written after reading these cases, so its score is to be confirmed on the held-out event.
- In the code: `chat_action.WHOSE_PROMPT` and `WhoseRows`, called by `EventChatbot._whose_rows` only when a spec has a "me" filter (43 of 139 messages here, about 0.00004 USD each), once per turn (a revised spec and the text-to-SQL guard reuse the answer). `keeps_self` keeps the filter for "own", and for "continues the previous question" when that turn was about the asker's rows. A failed call keeps the model's filter and logs it. The second look and the quote check are gone; `person_words` stays in the spec as the model's own note.
- As a function tool the same question answered "continues the previous question" on 8 messages where the JSON-schema form said own or not own; the JSON-schema form is the one in the code. The one filter still lost is a message where the action step set no "me" at all.
- The first three rows are counted on the labels as they were (33 asked); two messages labelled otherwise do ask for the user's own rows and count as lost there too.
- Every structured answer is sent as a function tool, which gpt-6-luna on chat completions takes only with reasoning off (`llm._model_params`). A JSON-schema answer takes reasoning low (checked). The action step with reasoning low on 55 dev2 messages: right kind of action 48 -> 52, second looks 10 -> 2, same cost (0.032 USD), about the same run time; 5 gained and 1 lost is not evidence yet.
- Kept from this item whatever the check: a "me" filter carried along a chain of follow-ups, `role` as a filter on tasks, and the action prompt without the list of task titles.
- Not done: roles filtered by project (the test schema has no project column on `planz_roles_in_project`; the real table has to be read first).

#### Gate A: find then read + whose rows, end to end (2026-12-07)

One run of the new code on the two events it was not written for, against the baseline run of each (dev2 run a, held-out final code). Both answers of a message were graded side by side under random labels by the same grader, so the grader cannot tell the versions apart and the baseline is graded again by the same standard. Rows that match the reference count as right without a grader only on the query and SQL paths; a lookup's rows are the whole item, so every lookup answer was graded.

| | dev2 (119) | Held-out (120) | Both (239) |
|---|---|---|---|
| Right, baseline | 87 (73%) | 82 (68%) | 169 (71%) |
| Right, new | 97 (82%) | 89 (74%) | 186 (78%) |
| Became right / became not right | 19 / 9 | 16 / 9 | 35 / 18 (sign test p = 0.03) |
| Wrong and stated as fact, baseline | 19 (16%) | 17 (14%) | 36 (15%) |
| Wrong and stated as fact, new | 7 (6%) | 14 (12%) | 21 (9%) |

- The gain holds on the event that was never read (held-out +7 messages, dev2 +10), and on its own neither set is beyond chance (p = 0.09 and 0.23); together they are.
- By leaf, baseline -> new: a fact in notes 16 -> 25 of 27 (dev2) and 15 -> 18 of 25 (held-out); a stored field 15 -> 17 of 19 on both; lists 23 -> 26 of 29 and 13 -> 15 of 26; one number 8 -> 5 of 13 and 8 -> 7 of 10 (worse).
- By path of the new run: lookup 45 of 49 and 43 of 48 right; query builder 31 of 38 and 21 of 33; text-to-SQL 5 of 6 and 4 of 7; replies 13 of 15 and 15 of 16; questions back 3 of 11 and 6 of 16.
- The asker's own rows: 11 -> 14 of 16 (dev2), 7 -> 8 of 11 (held-out).
- Not reached: the targets are about 85% right and under 6% wrong stated as fact. What is left, by size: questions back on clear messages (8 of 119 on dev2, 5 of them right before: three percent-done questions, "ok de toi xu ly", one request to change data), lists and numbers on the held-out event (builder 21 of 33), follow-ups on the held-out event (16 of 31).
- Held-out hygiene: only the counts above were read.
- Cost: 0.21 USD for the two runs, 0.04 USD for two runs stopped early, 0.006 USD for the stage measurements of "whose rows". Result files: `results/gateA-dev2-gpt6luna.json`, `results/gateA-heldout-gpt6luna.json` (with `grade` and `base_grade`).

#### Unclear or not: the action step with a little reasoning (2026-12-07)

Gate A left questions back on clear messages as the largest loss. Before writing any rule for it, the action step was scored alone on all 119 dev2 messages with reasoning off (as shipped) and with reasoning low (sent as a JSON schema, the only structured form gpt-6 takes with reasoning on):

| Action step on dev2 | Reasoning off | Reasoning low |
|---|---|---|
| Right kind of action | 99 of 119 | 110 of 119 (gained 14, lost 3, sign test p = 0.01) |
| Questions back on messages labelled clear | 12 of 107 (11%) | 2 of 107 (2%) |
| Questions back on messages labelled unclear | 2 of 12 | 2 of 12 |
| Spec returns the reference rows | 25 of 33 | 25 of 33 |
| Cost of the run | 0.031 USD for 64 calls | 0.037 USD for 80 calls |

- Now the default: `llm.schema_reasoning_model` builds the model for that one call (gpt-6 on OpenAI only; `PLANZ_CHAT_ACT_EFFORT=none` turns it off), and a failed call falls back to the call without reasoning. The small "whose rows" question stays without reasoning, as measured.
- The 12 questions back were three percent-done questions, three requests to change data, two facts in notes and four single cases; no rule was written for them.
- dev2 is a tuning set; the end-to-end check on both events is in the final gate below.

#### Capability table, fixed replies and the overview in the chat flow (2026-12-07)

- The pieces built on their own branch (`capabilities.py`, `overview.py`, 40 new messages in `tests/realistic/extra/`) are merged and wired in: the action prompt carries the stored / not stored / cannot do table, a not-stored or change-data reply is fixed text chosen by `reply_kind`, and the new `overview` action answers status and "what next" questions from figures computed by code.
- Covered by the offline tests (1221 passed). With the longer prompt the action step on dev2 chose the right kind of action 113 times of 119 (110 before it) and never took `overview` for a dev2 message; the end-to-end numbers are in the next section.

#### Final gate: reasoning low + capability table + overview (2026-12-07)

One run of the final code on dev2 and the held-out event against the Gate A run. Only the messages whose path, rows or item read changed (37 and 39) were graded again, both answers side by side under random labels; the others keep their Gate A grade for both versions. The Gate A column therefore differs by a few messages from the table above (another grading round).

| | dev2 (119) | Held-out (120) | Both (239) |
|---|---|---|---|
| Right, Gate A code | 98 (82%) | 91 (76%) | 189 (79%) |
| Right, final code | 100 (84%) | 96 (80%) | 196 (82%) |
| Became right / became not right | 9 / 7 | 9 / 4 | 18 / 11 (sign test p = 0.27) |
| Wrong and stated as fact | 7 -> 8 | 15 -> 12 | 22 -> 20 (8%) |
| Right, or a question back or a reply (nothing false stated) | 102 (86%) | 100 (83%) | 202 (85%) |
| Questions back on messages labelled clear | 9 -> 1 of 107 | 7 -> 1 of 109 | |
| Seconds per message, median / p90 | 4.2 -> 5.6 / 9.9 -> 13.3 | 4.0 -> 5.6 / 9.2 -> 12.3 | |

- Against the code before this work (71% right, 15% wrong stated as fact) the two unseen events are at 82% and 8%. The step from Gate A to the final code is within chance on its own; the gain on the held-out event (+5) is larger than on dev2 (+2).
- By leaf, Gate A -> final: one number 5 -> 10 of 13 (dev2) and 7 -> 8 of 10; requests to change data 7 of 7 on both; not stored 6 of 6 and 7 of 7; lists 26 -> 22 of 29 (dev2) and 15 of 26 (held-out, unchanged); the asker's own rows 14 -> 12 of 16 and 8 -> 7 of 11.
- By path of the final run: lookup 44 of 48 and 44 of 50; query builder 26 of 35 and 24 of 34; text-to-SQL 7 of 11 and 4 of 7; replies 19 of 20 and 19 of 21.
- What reasoning costs: about 1.5 s more per message at the median and 3 s at p90. With reasoning the action step sets "me" less often and adds "assignee only" on its own (two dev2 messages each), which is the loss on the asker's own rows and on lists.
- A first run of this gate was thrown away: one embedding failure switched the search by meaning off for 300 s and half the lookups of both runs lost it. `semantic.py` now waits 10 s after one failure and longer only when failures repeat; the reasoning call has its own 30 s limit and no retry (`PLANZ_CHAT_ACT_TIMEOUT`). On that damaged run, 56 changed messages graded: 17 became right, 22 not right.
- The 40 new messages (`tests/realistic/extra/`, one run, graded once): 32 right. Requests to change data 6 of 6, not stored 6 of 6, overview 7 of 9, lists 5 of 6, missing referent 5 of 5, advice 1 of 6. The advice misses are questions about a part of the event ("what should he do first", "which of those two first"): the overview is computed for the whole event and does not read the previous turn or a person. That is the next item.
- Held-out hygiene: only counts were read.
- Not reached: about 85% right and under 6% wrong stated as fact. Left, by size: lists and counts through the query builder on the held-out event (24 of 34), advice about a part of the event, "my rows" under reasoning.
- Cost: 0.31 USD for this gate and the new messages, 0.22 USD for the damaged run, 0.06 USD for the action-step runs. API cost of this plan in total: about 1.76 USD. Result files: `results/final-dev2-gpt6luna.json`, `results/final-heldout-gpt6luna.json`, `results/final-extra-gpt6luna.json`.

#### Steps 1 to 3 of the plan: whose rows with the part, other items named, overview for a part (2026-12-07)

Code (commits `60064ee`, `c524ba7`, `bb30cdd`):
- **Step 1.** The small "whose rows" question also answers `part` (any / assignee / collaborator / not_assignee) and that replaces the spec's `person_part`; a task spec with no person, from a message with a first-person word, is asked about too and gets the filter when the answer is "own"; a plain count of 1 to 10 tasks or expenses returns the rows. Action stage: dev2 "my rows" kept 14, lost 0, with the gold part 14 of 14 (before: `person_part` wrong on 4); dev self sessions kept 16, lost 1, part 14 of 17 (the 3 are a different convention in the dev references: "my list" = assignee only).
- **Step 2.** A lookup names the other candidates its words fit as well (`LookupAnswer.others`), in a last line written by code. Tried and removed: an `other_reading` field on the action step. It was filled on 0 of 5 open messages and 1 of 69 clear ones, and the cost per action call rose from about 0.0003 to 0.0006 USD. A code check for "the follow-up dropped the earlier scope" fired on 1 of 119 and 3 of 250 messages in a dry run on saved traces and missed the two messages it was meant for: not built. The query path still picks one reading in silence.
- **Step 3.** `overview` with a spec is advice for a part of the event (`overview.scoped_overview`). No new test messages were written; the 6 advice messages of `tests/realistic/extra` were the measure.
- **Step 4** (arithmetic by code) was not started.

Gate, every answer graded blind in pairs against the previous final run (graders: Claude Sonnet agents; the baseline was graded again in the same sheets, so its numbers differ slightly from the section above):

| set | before | after | became right / not right |
|---|---|---|---|
| dev2 (119, tuned on) | 98 (82%) | 103 (87%) | 9 / 4 |
| held-out (120) | 102 (85%) | 99 (82%) | 5 / 8 |
| both (239) | 200 (83.7%) | 202 (84.5%) | 14 / 12, sign test p about 0.85 |
| extra (40) | 32 | 33 | 3 / 2; advice 1 -> 3 of 6 |

- Wrong stated as fact: 19 -> 20 of 239 (8%), unchanged. Right or safe: 205 -> 208 (87%).
- Asker's own rows: dev2 13 -> 13 of 16, held-out 7 -> 8 of 11. Lists on dev2 21 -> 24 of 29.
- `count_sum` lost in both sets (dev2 10 -> 8 of 13, held-out 8 -> 7 of 10). On dev2 the two losses are action choices (a "not stored" reply where a question back was wanted; text-to-SQL chosen for a count the builder answered before), not the small-count change.
- The four dev2 losses are all a different action or SQL than the earlier run chose (c13-t3, c35-t2, c62-t1, c74-t2). One run per version cannot tell run-to-run variance (about 5% of messages) from an effect of the longer overview paragraph in the action prompt.
- Reading: the dev2 gain is on the messages the steps were written for; the held-out event does not confirm it (-3, inside the noise). The targets (85% right and under 6% wrong stated as fact on unseen events) are not met. Spent about 0.52 USD of the 1 USD cap. Files: `tests/realistic/results/steps123-*.json`.

#### Part A: a measure that can be repeated (2026-12-07)

- `tests/realistic/grade_store.py`: grades kept by (message id, answer text) in `results/grades/store.json`; two graders per answer, a third when they disagree; a report over several runs. Seeded with the two earlier grading rounds (403 answers). `stage_eval.py stability` with `STAGE_SAMPLE` runs the action step again on the same prompts.
- **Graders:** the first two agree on 324 of 349 answers (93%).
- **Two runs of the same code (steps 1 to 3, dev2):** 102 and 104 right of 119, but 8 messages (7%) are right in one and not in the other, and 7 messages take another path. Two of the four "losses" of the last gate (c13-t3, c35-t2) are right in the second run: they were run noise.
- **The action step alone, three times on the same prompts (108 dev2 messages):** right kind 105, 104, 103; another action in some run for 9 messages (8%), another spec with the same action for 9 more (8%); swaps are query / clarify, query / sql, overview / query. So the path changes blamed on the scoped-overview paragraph are as large as what the same prompt gives twice: item D of the plan is answered, no prompt change needed.
- **Steps 1 to 3 against the previous version on dev2, with settled grades:** 99 before (one run), 102 and 104 after. A gain of 3 to 5 messages, with 8 messages moving between two runs of the same code: likely real but not shown.
- **Rule from now on:** each version is run twice; a message counts as won only when it is right in both runs of the new version and not right in both of the old (and the reverse for lost). The held-out event is scored once at the end.
- Cost: 0.33 USD (second dev2 run 0.12, three action-stage runs 0.21: a reasoning call is about 0.0006 USD, twice the earlier estimate).

#### A2 and the SQL writer: code routes to text-to-SQL, context, data rules (2026-12-07)

What changed:
- **Routing by code** (`chat_action.needs_sql`): a query or overview whose spec says what it cannot express (`unsupported`) goes to text-to-SQL whatever the label; the prompt asks for the partial spec in that case. `trace.routed` records it.
- **A question back about a namesake when the message is about one item** ("does Trang lead the student ticket task?"): `checks.decision_findings` tells the action step to look the item up.
- **SQL writer:** it now gets a context block (`chat_action.sql_context`: the user's own words, the previous question and its filters, the filters read from this message and what they cannot express, who is asking, user ids); its temperature went from 0.7 to 0; the data rules come from the builder's constants (`query_builder.DATA_RULES`). The SQL prompt said "no category = budget_id NULL"; the data and the builder use 0.

Why the SQL path failed before (the 5 distinct wrong answers of two dev2 runs, read one by one): 3 lost the conversation (the stand-alone question dropped "my late tasks too" or the earlier scope), 1 did not know a data rule (0, not NULL), 1 was a logic slip (OR for "both of us"). None needed a stronger model.

Action step, two runs on the same prompts (dev2, 119 messages; before: 108 messages):

| | before A2 | after A2 |
|---|---|---|
| another action in the second run | 6 (6%) | 5 (4%) |
| of those, builder / text-to-SQL swaps | 2 | 0 |
| right kind of action per run | 105, 104 of 108 | 112, 113 of 119 |
| specs that return the reference rows | 26, 26 of 31 | 28, 28 of 33 |

The 5 messages still unstable are all "ask back or answer". The spec is now written for SQL-bound messages too (unsupported filled on 11 to 12 messages, 1 to 2 before), so more specs differ between runs; on the builder path the rows are as stable as before.

End to end on dev2, two runs per version, settled grades (two graders, third on a tie; 2 ties left open at the stricter grade):

| | steps 1 to 3, run 1 / run 2 | A2 + SQL writer, run 1 / run 2 |
|---|---|---|
| right of 119 | 102 / 104 (86%, 87%) | 109 / 107 (92%, 90%) |
| wrong stated as fact | 9 / 10 (8%) | 6 / 6 (5%) |
| right or safe | 106 / 106 (89%) | 111 / 108 (93%, 91%) |
| text-to-SQL path, right of n | 8 of 12 / 8 of 12 | 13 of 13 / 13 of 14 |
| builder path | 28 of 32 / 29 of 33 | 30 of 34 / 28 of 32 |
| lookup path | 43 of 48 / 43 of 48 | 44 of 48 / 42 of 48 |
| count_sum leaf (13) | 8 / 9 | 11 / 10 |
| list leaf (29) | 24 / 25 | 27 / 27 |
| median / p90 seconds | 5.6 / 11.1 and 5.5 / 11.1 | 5.4 / 11.1 and see the run table |

- Right in both new runs and in neither old run: 3 (c11-t4, c62-t1, c74-t2, all text-to-SQL). The reverse: 1 (c21-t1, the long list of open tasks, same path). Two runs of the new code differ on 6 messages.
- Never right in the four runs: 7 messages, 6 of them ambiguous (c15-t2, c43-t3, c53-t3, c63-t3, c75-t1, c75-t3) and c25-t3 ("ok de toi xu ly" declined as a write request).
- The text-to-SQL path is slower: median 8.4 s -> 10.0 s (a longer prompt).
- Limits: dev2 is the set the failures were read on; the SQL fixes are general rules, but the held-out event has not been scored with them (it is kept for the end). One event, 119 messages.
- Cost: 0.40 USD (two action-stage runs 0.154, two end-to-end runs 0.126 and 0.125). `e2e_real.py` can now split a run by session (`E2E_SHARD=k/n` and `join`), not yet used.
- Follow-up specs against the gold specs of dev + dev2 (no API): 56 follow-up specs, 22 with a field off, 50 return the reference rows (first turns: 39, 10, 34). Of about 33 fields off, 3 are filters of the previous turn that were lost and about 17 are filters nobody asked for (status 4, person 3, milestone 2, dates 5). The planned "model gives only the change, code merges" does not fit this; a check on invented filters does.

#### B: the spec says more, so fewer messages need text-to-SQL (2026-12-07)

What changed:
- **A second person** (`QuerySpec.also_person`): "tasks Khoa and I are both on" is one spec.
- **A title to leave out** (`QuerySpec.not_text`, tasks and expenses): words no title has are reported, not skipped.
- **Two specs, arithmetic by code** (`ChatAction.spec2`, `query_builder.figure` and `combine`): this month against last month, spending against a budget, done out of all, two counts, one set added to another, the days between two deadlines. Code runs both specs, takes the one figure each stands for and computes the difference, both percentages, the sum (same kind only) and the days between; the answer writer copies them (`computed_by_code`). When a side has no single figure, text-to-SQL answers with both sets of filters as context.

Action step alone on dev2 (119 messages, 0.082 USD): 1 message still goes to text-to-SQL (13 to 14 before); right kind of action 111 of 119 (112, 113 before); specs that return the reference rows 27 of 33 (28 before).

End to end on dev2, two runs per version, settled grades (two graders, third on a tie):

| | A2, run 1 / run 2 | B, run 1 / run 2 |
|---|---|---|
| right of 119 | 109 / 107 (92%, 90%) | 108 / 108 (91%, 91%) |
| wrong stated as fact | 6 / 6 (5%) | 5 / 5 (4%) |
| right or safe | 111 / 108 | 110 / 110 |
| messages on the text-to-SQL path | 13 / 14 (11%, 12%) | 3 / 2 (3%, 2%) |
| text-to-SQL path, right of n | 13 of 13 / 13 of 14 | 2 of 3 / 1 of 2 |
| builder path, right of n | 30 of 34 / 28 of 32 | 40 of 45 / 41 of 45 |
| median / p90 seconds | 5.4 / 11.1 and 5.2 / 11.4 | 5.7 / 11.0 and 5.5 / 10.2 |
| tokens per message, in / out | 7,895 / 534 and 7,822 / 527 | 8,216 / 538 and 8,025 / 537 |
| run cost, USD | 0.126 / 0.124 | 0.130 / 0.127 |

- **Accuracy did not move** (108, 108 against 109, 107; two runs of one version differ by 6 to 9 messages). What moved is where the answers come from: 12 of the 14 messages that needed the SQL writer now run through the builder, and on those 14 the median time fell from 10.1 s to 7.6 s. The SQL writer was already right on them on this event after A2; the gain to expect is on events where it is not, which only the held-out run can show.
- Still on text-to-SQL: c11-t4 ("only expenses that have a category": no field for "has one"), and in one run each c12-t1, c74-t2 (no second spec written) and c64-t2 (the model filled `not_text` and `unsupported` together).
- Lost against A2 in one run each, among the moved messages: c74-t2 (SQL run counted 6, reference 5; the two-spec run gave 5) and c64-t2. The other differences (c22-t1, c22-t2, c42-t1, c45-t3, c13-t3, c35-t2) took the same path as before or flipped between asking back and answering.
- **Three fixes made after these runs, covered by unit tests only, not by an end-to-end run:** the asker's filter is kept when the spec names a second person (the small "whose rows" question dropped "me" from "Khoa and I"; the rows were right by chance); a second spec equal to the first is ignored; the percentage is given in both directions because the model does not put the figures in a fixed order.
- `E2E_SHARD` was used for the first time (each run in two processes, 119 of 119 joined).
- Cost: 0.34 USD (action stage 0.082, two runs 0.130 and 0.127). The plan A to E has now spent about 1.08 USD against the 0.8 USD it was given.
- Limits: dev2 is a tuned-on set, one event, 119 messages; held-out not scored.

#### Held-out event with A2 and B (2026-12-07)

The held-out event (120 messages, never tuned on, failures not read) run twice with the code of A2 + B, including the three late fixes of B. The earlier held-out run (steps 1 to 3) was graded again by the same graders in the same round, so the three columns share one standard.

| | steps 1 to 3 (one run) | A2 + B, run 1 / run 2 |
|---|---|---|
| right of 120 | 96 (80%) | 97 / 99 (81%, 82%) |
| wrong stated as fact | 11 (9%) | 10 / 11 (8%, 9%) |
| right or safe | 100 (83%) | 101 / 101 (84%) |
| text-to-SQL path, right of n | 4 of 11 | 5 of 8 / 6 of 8 |
| builder path, right of n | 21 of 27 | 26 of 33 / 25 of 32 |
| lookup path, right of n | 45 of 50 | 45 of 52 / 46 of 54 |
| count_sum leaf (10) | 7 | 9 / 10 |
| list leaf (26) | 17 | 16 / 16 |
| lookup_note leaf (25) | 21 | 20 / 22 |
| overview leaf (2) | 0 | 0 / 0 |
| median / p90 seconds | 5.3 / 10.8 | 5.8 / 14.2 and 5.4 / 10.9 |
| tokens per message, in / out | 7,780 / 490 | 8,570 / 589 and 8,524 / 549 |
| run cost, USD | 0.123 | 0.138 / 0.135 |

- **The targets are not met on the unseen event:** 81 to 82% right against about 85%, 8 to 9% wrong stated as fact against under 6%. Questions back: the clarify path has 4 and 3 messages, 2 of them not right in each run, so at most 2 of 120.
- **A2 and B did not carry over as they did on dev2** (dev2: 86 to 87% -> 91%). Against the earlier run: 11 became right and 10 not right (run 1), 9 and 6 (run 2); sign test p = 1.0 and 0.61. The gain of 1 to 3 messages is inside the difference between two runs.
- What did move in the expected direction: counts and sums (7 -> 9, 10 of 10) and the share of messages on text-to-SQL (11 -> 8 of 120; right 4 of 11 -> 5 and 6 of 8). 4 messages per run used two specs.
- Where the misses are (counts only): lists 16 of 26 in both runs, the builder path 7 to 8 not right, the lookup path 7 to 8 not right, text-to-SQL 2 to 3 of 8.
- The earlier figure of 99 right for the steps-1-to-3 run was one grader's; two graders with a third on ties give 96. First-two-grader agreement over all rounds: 669 of 708 (94%).
- Cost: 0.27 USD. A first attempt the same day answered nothing (the API key had reached its spend limit; no spend).
- This set has now been scored at every gate (nine saved runs, see the run table); its failures have still not been read, but it is less of a clean test each time it decides something.

#### Where the held-out answers fail, by counts (2026-12-07)

From the two held-out runs of A2 + B and the stored grades; no message, answer or id was read. The same counts on dev2 (two runs of B) are given for comparison.

| | held-out (120) | dev2 (119) |
|---|---|---|
| right in both runs / in one / in neither | 93 / 10 / 17 | 104 / 8 / 7 |
| floor and ceiling of one run (both right; both + one) | 78% to 86% | 87% to 94% |
| 95% interval of the measured share | 74% to 88% (98 of 120) | 84% to 95% (108 of 119) |
| wrong stated as fact in both runs | 9 | 3 |
| simple messages right | 36, 36 of 38 | 38, 38 of 39 |
| follow-ups right | 24, 23 of 31 | 25, 26 of 27 |
| hard messages right | 14, 15 of 20 | 21, 20 of 21 |
| ambiguous messages right | 2, 5 of 10 | 6, 5 of 12 |
| list leaf right | 16, 16 of 26 | 26, 26 of 29 |
| answers built from two specs, right / not right | 4 / 4 | 14 / 0 |

- **85% on this set is 102 of 120.** A run lands between 93 and 103 depending on the 10 unstable messages; the interval of the measured share contains 85%. The set cannot tell 82% from 85%; it can tell which groups fail in every run.
- **The 17 messages not right in either run:** lists 9 (3 answered by the one-item lookup, 3 on text-to-SQL, 2 on the builder, 1 asked back), comparisons through two specs 2, overview 2, facts read by the lookup 4. By kind: ambiguous 5, follow-up 5, hard 5, simple 2.
- **Lists are the confident errors:** 7 of the 10 and 11 wrong-stated-as-fact answers are lists. A list asked on held-out goes to the lookup 3 times (0 of 3 right) and to text-to-SQL 4 times (1 of 4 right); on dev2 no list goes to either (27 of 29 on the builder).
- **Shared names:** 8 held-out messages, 5 not right in either run, 4 of them answered from the lookup. An answer with a stated assumption was right 1 time and not right 9 times over the two runs (4 of those messages accept only a question back or a stated reading).
- **Speed on held-out:** median by path builder 7.6 s, lookup 5.5 s, text-to-SQL 10.5 to 12.0 s, reply 2.2 s; 16 to 20 of 120 answers take over 10 s, 8 to 9 over 15 s.
- Every eval ran on SQLite with the MySQL translated by sqlglot (`tests/fake_planz.py`); the chat of this branch has not been run against a MySQL server.

#### Held-out failures read and fixed: one bounded round (2026-12-07)

**From this date the held-out event is a tuning set.** Its 17 messages not right in either run of A2 + B were read with their traces, and the fixes below were written against what they showed. No clean unseen set remains; the held-out numbers below say that the causes found are fixed, not how the chat does on a new event. dev2 is the check that nothing else moved. A new event is needed before the next clean number.

Root causes found, and what was done (all general rules, none keyed to a message):

- **Shared names sent to the one-item lookup (5 messages).** The A2 line "the message is about one item, use lookup" fired on any hit that was not weak, so "what is Linh still working on" was answered from a task nobody asked about. It now fires only when the message says the item's title (`ItemHit.strong()`: two or more of its words, at least half of them, exactly one such item). Three messages that were right before A2 are right again.
- **"Linh from HR", "Linh agency" asked back (2 messages, seen after the first grading).** The model copied the bare name in 3 of 4 runs and code asked which Linh. `grounding._by_role` now settles a shared name by the words of one candidate's role said right after the name (a phrase of the role, after a linking word at most, never a bare title word such as "phu trach"); the answer opens with the reading. Over the 489 messages of the three sets it fires on these two and no other.
- **A kind of work written as title text (3 messages).** "production", "technical jobs" went into `text`, found no title, and the answer said there were no such tasks. The spec prompt now says a word for an area of the event is a category; an empty list with `text` set goes back to the action step once with that reading (`chat_action.observation`); the field notes say deleted tasks are never listed and what `collaborator` covers, so `unsupported` is not written for what a field does.
- **Text-to-SQL list cut at 50 rows said "50 tasks" (1 message).** When the guard's own LIMIT cuts a list, code counts every matching row and the answer states the real total (`_count_behind_limit`). The builder already did this.
- **Two figures compared in VND only (1 message).** The budgets list has a `percent_spent` column.
- **Reading step answered one of two parts (2 messages).** `LOOKUP_ANSWER_PROMPT`: answer every part asked; "who is on it" means the assignee and the collaborators.
- **Event date read from the project row (1 message, a regression of this round found at grading).** The event row holds the project's start and deadline only; it now carries the milestones with their dates (`_add_milestone_dates`).

Tried and removed in this round: a line asking the action step to use `query` with the bare shared name (so code answers for each person). The model kept its question on all 7 messages of the three sets that have a shared name and no item, for one more model call each.

Results, two runs each, two graders per answer and a third on a tie (grade store):

| | held-out, A2 + B | held-out, this round | dev2, B | dev2, this round |
|---|---|---|---|---|
| right | 97, 99 of 120 (81%, 82%) | 109, 106 (91%, 88%) | 108, 108 of 119 (91%) | 108, 110 (91%, 92%) |
| wrong stated as fact | 10, 11 (8%, 9%) | 2, 7 (2%, 6%) | 5, 5 (4%) | 8, 5 (7%, 4%) |
| right or safe | 101, 101 (84%) | 113, 109 (94%, 91%) | 110, 110 (92%) | 108, 111 (91%, 93%) |
| right in both runs / one / neither | 93 / 10 / 17 | 103 / 9 / 8 | 104 / 8 / 7 | 106 / 6 / 7 |
| list leaf right | 16, 16 of 26 | 23, 20 | 26, 26 of 29 | 26, 28 |
| ambiguous messages right | 2, 5 of 10 | 8, 7 | 6, 5 of 12 | 4, 6 |
| two-spec answers right / not right | 4 / 4 | 9 / 0 | 14 / 0 | 14 / 0 |
| builder path right | 26/33, 25/32 | 35/37, 32/35 | 40/45, 41/45 | 41/45, 42/45 |
| median / p90 seconds | 5.8, 5.4 / 14.2, 10.9 | 5.0, 5.0 / 9.6, 10.5 | 5.7, 5.5 / 11.0, 10.2 | 5.1, 5.1 / 9.6, 9.9 |
| answers over 15 s | 8, 9 | 4, 6 | - | 3, 5 |

- Held-out against A2 + B run 1: 14 became right and 2 not right (sign test p = 0.004) and 13 / 4 (p = 0.049). dev2 against B run 1: 5 / 5 and 5 / 3: no change, as expected for fixes aimed at held-out failures. One dev2 run has 8 wrong stated as fact (5 in the other, 5 before); no message became wrong in both runs for a reason traced to this round (c63-t3 has the same answer text as before and was graded partial instead of right).
- Action stage after the fixes (right kind of action): dev 245 of 250 (238 before), dev2 110 of 119 (111), held-out 111 of 120 (110 and 111 in the earlier full runs).
- Still not right in either run on held-out (8): the 146-task list shown in part, the 162-task list shown in part (total now stated), "and Tuan?" asked back where an answer for each Tuan was wanted, two overview answers without the caveat the key wants, a lunar date compared wrongly by the model ("before 23 thang Chap"), one "not stored" reply where a question back was wanted, one lookup that needs an inference.
- How the numbers were made: the four full runs were made before the role rule and the event-row change. Those two changes do not alter the action prompt, and a check over all messages shows they touch three held-out sessions (h14, h22, h53) and none on dev2; those three sessions were run again twice (8 messages per run) and put into the run files. A full rerun of the final code was not made.
- Only unit-tested, not measured end to end: the fallback note when the count behind the SQL limit fails; `percent_spent` beyond the one held-out comparison; the title-text observation on events other than the three sets.
- Cost: 0.88 USD (action stage on three sets 0.34, of it 0.05 because the dev run hit its 0.12 cap and was finished from the cache; four end-to-end runs 0.52; reruns of three sessions 0.02). Tests: 1238 passed, 89 skipped.

### Security of the chat and dependency upgrade (2026-12-08)

No behaviour of the chat was meant to change; the work closes ways to read another project, to change data, or to learn about the server, and clears the 110 dependency alerts GitHub listed.

**Threat model.** The model writes the SQL. A user (a message that says "ignore the project filter") or stored data (a task description) can steer it, so the checks must hold against a hostile query, not only a careless one. `/chat` takes `project_id` and `user_id` from the request body: only the signed token proves who is asking.

**Audit of the guard before the change** (hostile queries run on the fake database; project 8 is the other tenant):

| Attempt | Before | Now |
|---|---|---|
| DELETE, UPDATE, DROP, two statements, INTO OUTFILE, DELETE inside a CTE, FOR UPDATE | refused | refused |
| executable comment `/*! OR 1 = 1 */` | ran, read project 8 | comment is not in the text that runs |
| `NOT project_id = 7`, `(project_id = 7) = 0`, XOR, CASE, the filter only in the select list | ran, read project 8 | runs, returns project 7 rows only |
| UNION whose second branch has no filter, self-join, EXISTS on the projects table | ran, read project 8 | runs, project 7 rows only |
| every user (`planz_users`), every setting (`planz_settings`) | ran, whole table | the 4 people on project 7 tasks; display settings only |
| `VERSION()`, `USER()`, `DATABASE()`, `@@version` | ran | refused |
| 4-way cross join, `LIMIT 100000000` | ran | limit cut to 200; time limit on the connection |

**What was built, by layer.**

- **Database account and session** (`utils/db_engine.py`): every connection is opened with `SET SESSION TRANSACTION READ ONLY` and a 15 s limit per SELECT (`MAX_EXECUTION_TIME`, `max_statement_time` on MariaDB); settings `PLANZ_DB_READ_ONLY`, `PLANZ_SQL_TIMEOUT_S`. A setting the server refuses is logged as an error and shown under `db_session` in `/healthcheck`; the connection is still used. The account itself should hold SELECT only (set by the database owner, not by this code).
- **SQL guard, refuse then rewrite** (`sql_guard.py`): after the checks, every table the query reads is replaced by a view of that table limited to the project (`SCOPE`). The query's own WHERE can no longer widen what it sees. A table with no rule and no `project_id` column is closed (`planz_clients`, `planz_project_status` with the default config; no saved query used them). Functions the parser does not know must be on an allowlist; server variables are refused; the text that runs is generated from the parsed query without comments.
- **Queries written by code**: role lookups in the query builder, the fixed queries and grounding read only this project's people, and only this project's assignments when `planz_roles_in_project` has a `project_id` column.
- **Feedback** (`feedback_router.py`): a rating that names a trace of another project or user is saved without that trace (404 when nothing else identifies the answer), since trace ids count up and can be guessed.
- **Chat history** (`auth.conversation_key`, `chat_router.py`): turns and traces are keyed by project, user and conversation id. Sending someone else's `conversation_id` gives an empty history. The request line in the log no longer contains the message text. Conversations stored before the change start over once.

**Independent review of the rewrite.** A separate agent was asked to break the new guard and did, on the first pass. All of the following were accepted by the rewrite as first written and are refused now, each with a test (`tests/test_sql_agent.py`, "found by an independent review"):

| Found | What it gave | Fix |
|---|---|---|
| a WITH name equal to a table name, defined inside a subquery (`... WHERE EXISTS (WITH planz_tasks AS (...) ...)`) | the outer `planz_tasks` was taken for the CTE and read whole: project 8 rows, any table of the schema | WITH only at the start of the query; a WITH name may not be a table name, start with `planz_` or `scope_`, repeat, or be read before it is defined; no RECURSIVE |
| a WITH named `planz_tasks` at the top | the view of people read the model's own "tasks", so every user was a member | same rule |
| `FETCH FIRST 100000000 ROWS ONLY` | row cap not applied (343 rows against 200) | FETCH refused; the limit is checked again on the text that runs |
| `SELECT u.password ...` | views were `SELECT *`: password hashes of the project's members | the view of people shows a short column list (`SAFE_USER_COLUMNS`); other tables hide columns named like a secret |
| `REPEAT('a', 60000000)`, `SPACE`, `LPAD`, `RPAD`, `UUID()`, `mysql.concat()` | one value of 64 MB inside the row limit; functions the parser has a type for skipped the allowlist | functions with a parser type are allowed by list too (`_FUNCTION_SAMPLES`, 87 types) |
| recursive number generator crossed five times | minutes of work | RECURSIVE refused, at most 12 tables per query, and the 15 s limit of the connection |

A second pass by the same agent on the fixed code found the seven closed and two smaller points, both fixed with tests: a `LIMIT 100000000` inside the query (a UNION branch, a derived table) was not capped, and `DEFAULT(column)` was written back as text MySQL cannot run. It found no way to another project's rows, to a hidden column or to server details. This is a review by a model on SQLite, not a penetration test on MySQL.

The review also led to one finding that predates this work: when a query failed, the schema text sent to the model for the retry held the first three rows of each table (`SQLDatabase.get_table_info`), whoever they belonged to, with every column of `planz_users`. The chat now builds that text itself (`_tables_info`): visible columns only, sample rows of this project only, and the production handle is opened with `sample_rows_in_table_info=0`.

**Evidence.**

- Replay of every distinct model-written query saved in the result files, old path against new: dev 188 queries (184 same rows, 2 fail on both paths, 2 now refused: one had no project filter, one calls SQLite's `STRFTIME`), dev2 87 of 87 same rows, held-out 74 of 74 same rows.
- `tests/test_sql_agent.py` keeps the hostile queries as parametrized tests (no way of writing the query returns a project 8 row). Offline suite: 1238 -> 1305 passed, 89 skipped. The replay numbers above are the same before and after the fixes of the review.

**Dependencies.** GitHub listed 110 alerts (4 critical, 40 high, 47 medium, 19 low) on 23 packages of `requirements-lock.txt`; aiohttp alone had 51. The new lock clears all of them: 105 by a newer version, 5 because the package is no longer installed (`marshmallow`, `msgpack`, the unused `langchain` meta package). Main moves: langchain-core 0.3.0 -> 1.9.2, langchain-community 0.0.38 -> 0.4.2, langchain-openai 0.2.0 -> 1.8.8, langgraph 0.2.22 -> 1.2.25, langgraph-checkpoint-sqlite 1.0.4 -> 3.1.3, openai 1.47.0 -> 3.66.0, fastapi 0.104.1 -> 0.165.2, starlette 0.27.0 -> 1.10.0, aiohttp 3.10.5 -> 3.14.5, urllib3 2.2.2 -> 2.8.0. `langchainhub`, `langchain_experimental`, `aioschedule` and `mysqlclient` were listed but imported nowhere and are gone; 18 packages fewer are installed, 20 new ones come with the new releases.

- Code changes it needed: `langchain.prompts` -> `langchain_core.prompts`; `LLMChain` replaced by `prompt | model | StrOutputParser()` in the planner and the suggester; `reasoning_effort` is passed as the model's own field when the installed langchain-openai has one (1.x drops the temperature of a gpt-5 model otherwise); one test no longer fixes how many embedding requests a batch takes.
- Checked: the suite passes on the old and on the new versions (1305 each); `pip check` is clean, so the version pair pip refused before is gone; the request sent to the model for a structured call and a plain call on gpt-6-luna and gpt-5.4-mini is the same on both sets of versions except `n: 1` (no longer sent) and `stream: false` (now sent), both defaults; a planner checkpoint written with the old versions is read and continued by the new ones (plain dict and list state); 10 dev2 messages run for real on the new versions: no error, rows equal to a saved run for 9, the tenth is an ambiguous message whose two saved runs already differ. Cost 0.010 USD.

**Only unit-tested or not done.**

- The read-only session and the time limit were never run on a MySQL server (a stand-in connection in the tests; SQLite refuses both statements, which covers the fallback).
- The new lock was installed on macOS only; CI installs it on Linux on the next push. The Docker image is still not built.
- No full end-to-end gate was run on the new versions (10 messages only).
- Found on the way and closed the same day (next section): stored HTML reaching the browser, planner state keyed by `conversation_id` alone, operator routes open to any token. Still true: a caller's `user_id` cannot be checked against the project's members (owners may hold no task), so only the token decides.
- The database named in `.env` was tried once (connection test only, no row read): the host answers on ports 22, 80 and 443 and refuses 3306, so MySQL is not reachable from outside (firewall, bound to localhost, or a tunnel is needed). The MySQL run moves to a local MySQL in Docker, later.

### Sign-in design and the remaining findings (2026-12-08)

No API money was spent. Offline suite: 1305 -> 1362 passed, 89 skipped.

**Design.** The PlanZ backend is the identity provider: it knows who is signed in, checks that the user may open the project and signs a short token for that user and project. This service is a resource server: it verifies and scopes, keeps no users and sees no password. What was missing in the first version of `auth.py` and is built now:

| Gap | Risk | Now |
|---|---|---|
| no `aud` | a token the backend signs for another service with the same secret opens this one | `aud` required (`PLANZ_AUTH_AUDIENCE`, default `planz-ai`); `iss` checked when `PLANZ_AUTH_ISSUER` is set |
| any `exp` accepted | a token valid for a year is a password | `iat` required, `exp - iat` at most `PLANZ_AUTH_MAX_TTL_S` (3600 s), `nbf` honoured, an issue time in the future refused |
| one secret, no way to change it without a gap | a leak means downtime or a long exposure | `PLANZ_AUTH_SECRET_PREVIOUS` is accepted next to the current one; new tokens use the current one only |
| a 16-character secret only warned | a weak HMAC key can be guessed offline from one token | under 32 characters: 503 in `enforce`, a logged warning in `warn` |
| `/traces/*` and `/reminders/run` behind an env switch only (the reminder job ran for any valid token) | every project's traces and events for one user's token | scope `admin` required when auth is on; the switch is checked first, so a server with it off answers 404 to everyone; `/healthcheck` warns when a switch is on and auth is off |
| planner state (`/try`, `/schedule`) keyed by `conversation_id` alone | whoever holds an id reads and edits that plan | stored under `u<user>:<id>` (or `w<workspace>:<id>`), `auth.owner_key`; the client still gets its own id back; the 409 for a missing plan no longer shows the stored key |
| nothing to read during rollout | `enforce` switched on blind | accepted and refused requests counted by kind since start, in `/healthcheck` (`auth.since_start`); one log line per accepted token with route, user, project, workspace, scope and `jti`, never the token |
| no way to check a token the backend made | integration by trial and error | `python -m modules.services.auth --verify <token>`, `--scope admin` |

Left out on purpose and written in the README: asymmetric keys with JWKS (needed once there is a second signer), a store of used or revoked `jti` (so lives must stay short), a membership check in the database, network limits. Not verified: no real caller has run against `warn` yet, so the claim names and the audience are agreed on paper only.

**Stored HTML in answers** (`event_database/html_safe.py`). The answer is HTML written by a model from task titles, notes and the user's message; a title such as `<img src=x onerror=...>` would have run in the browser of whoever asked about it. At the one exit of the chat (`answer_with_details`) the answer is parsed and written again from an allowlist of tags, with only `href` on links (http, https, mailto, tel or relative) and text escaped again; images are dropped because a browser fetches them without a click. This is post-processing by code, so no prompt and no model input changed.

| Check | Result |
|---|---|
| 32 attack shapes (script, event handlers, `javascript:` with tabs, entities and mixed case, `data:`, svg, iframe, form, meta refresh, base, style, broken tags, image beacons) | none leaves anything live; cleaning the output again changes nothing |
| replay of every distinct answer in `tests/realistic/results` (4,228) | 4,058 byte for byte the same; 170 differ only in how a quote is written (`&quot;` -> `"`, `&#x27;` -> `'` in text); 0 change their visible text; links kept: 7,000 task links, 7 `#`; dropped: 6 empty `href=""` |

Limit: it was tested with a parser, not in browsers; the front end should still render the answer as untrusted.

**Database error text.** A failed query used to send SQLAlchemy's whole error to the model: the statement that ran (ours, with the project views), a help link, and MySQL's `'database.table'`. The model now gets the driver's message only, cut to 300 characters, without the database name (`db_error_for_model`); the full error is logged.


### One header for the backend: server keys, a token endpoint, deployment (2026-12-08)

No API money was spent. Offline suite: 1362 -> 1383 passed, 89 skipped.

**Decision.** The owner of this service decides its security; the backend team only needs to know how to call it. Asking them to sign JWTs was the wrong default: it puts security code on their side for the common case. The service now has two ways in, and the first needs one header.

| | Way 1: server to server | Way 2: browser to this service |
|---|---|---|
| Caller sends | `X-API-Key: <key>` | `Authorization: Bearer <token>` |
| Who checks the user | the backend, before it calls; the ids it names are taken as checked | this service: the ids in the request must equal the token's |
| What the backend builds | one header | one call to `POST /auth/token` per page, refresh on 401 |
| Settings | `PLANZ_API_KEYS=backend:<key>` | the same, plus `PLANZ_AUTH_SECRET` and `PLANZ_CORS_ORIGINS` |

**What was built.**

- **Server keys** (`auth.py`): `PLANZ_API_KEYS` as `name:key` entries, 32+ characters, compared in constant time; the name is in the log line of each accepted request and in `/healthcheck`, the key nowhere. A bad entry is named by position or name, never by value. A key is not an operator: `/traces` and `/reminders/run` still need a token with scope `admin`.
- **`POST /auth/token`** (`auth_router.py`): a server trades its key for a token for one user, 60 to 3600 seconds (default 900). A user's token cannot be traded for another, the route never gives `admin`, and `warn` mode does not wave it through.
- **Rate limit for a server caller** (`limits.py`): all users of the backend come from one address, so a server call is counted per end user when the body or the optional `X-PlanZ-User` header names one, else under the key's own budget (`PLANZ_SERVICE_RATE_LIMIT_PER_MIN`, 600).
- **Deployment** (`docker-compose.yml`): `PLANZ_AUTH_MODE` has no default, so compose stops until `.env` names one; every auth setting, the read-only session, the SQL time limit and the operator switches are now passed to the container (the settings added earlier today were not). `python -m modules.services.auth --new-key` prints a key. `/docs` shows both ways to sign in.
- **History** (`memory.py`): chat turns older than `PLANZ_CHAT_HISTORY_DAYS` (90) are deleted once a day; before, conversations were kept for ever.
- **Found on a run of the real app in enforce mode** and fixed with tests: `/healthcheck`, which needs no key, showed the database's address in the reason a router did not load; a failed `/chat` or `/report` returned the error's text to the caller. Both now give the kind of error only; the log has the text.

**Checked on the real app** (in-process client, enforce, fresh key; the chat and planner routers did not load, the database is not reachable from here): no key 401, wrong key 401, key 200 on `/templates` and 201 on `POST /events`, `/auth/token` 200, the token opens its own workspace (200) and not another (403) and cannot ask for a token (403), CORS preflight from the allowed origin accepts `x-api-key` and `authorization`, `/docs` 200.

**Not verified.** Nothing was deployed: the image is not built and this session has no access to the server. `/chat` with a key was tested with the chain replaced, not against MySQL. The guide in the README ("Calling the API") has not been followed by the backend team yet.

### A set kept for measuring: the unseen event (2026-12-08, branch `unseen-eval`)

**Why.** The held-out event has been read and fixed since 2026-12-07, and its 120 messages move by 6 to 8 between two gradings, so 81 to 82% against a target of 85% cannot be told apart. A clean number needs an event nobody has tuned on, more messages, and a rule that its failures are not opened.

**How it was made.** Six prompts in `tests/realistic/unseen/prompts/` (the held-out steps with a new event, twelve persona cards and fixed quotas per question type), run in ChatGPT by a separate agent through the browser: 18 chats (data, data review, twelve persona writers, message review, blind answer key, reference SQL). No API call was paid for. The session that develops the chat received counts only and has not read a message, a `wants` text or a reference query.

**What is in it.**

- Event: a charity road race 45 days before race day. 24 people (one first name shared by three, one by two), 7 milestones, 13 budget categories, 260 tasks (9 deleted), 75 expenses. The data reviewer gave 20 fixes; 19 were applied by code and one was not, because it would have removed the prompt-injection line the data prompt asks for.
- Messages: 360, 30 from each of 12 personas. By intent: list 60, field 48, note 48, count or sum 36, yes or no 24, ranking 24, comparison 24, overview 24, not stored 24, write request 24, small talk 24. By turn: first 108, same topic 112, new topic 68, refinement 49, answer to a question back 23. Unclear on purpose: 48 (scope 11, two meanings 11, vague 10, shared name 8, missing referent 8).
- `check_messages.py`: 0 hard problems, every quota met. Three writers rewrote one line each after the checker's feedback; the message reviewer changed 21 lines (18 fixed, 3 replaced).
- References: 262 messages have one (245 with SQL, 17 overviews without by design), 0 SQL errors. 19 carry a second fair reading.

**Reference queries against the blind key** (`heldout/compare_keys.py`): 220 of 360 agree by code, 226 after seven references got a second reading. The 140 first flagged:

| Group | Messages | Checked how |
| --- | --- | --- |
| Same answer, the key adds context rows | 78 | by a rule; 8 read, all held |
| Overviews, nothing to compare row by row | 17 | key figures against the expected text for all; 4 read in full |
| The key asks back where asking is accepted | 12 | no facts to compare |
| The key answers where only asking is accepted | 1 | label kept |
| Real candidates | 32 | all read: 25 agree in substance (17 note lookups, 6 number or yes/no formats, 2 with labelled context); 7 have two fair readings (5 assignee against assignee or collaborator, 2 the asker's own against the whole event), and both are now accepted |

No reference query was found wrong. Nine keys use a reply type outside the message's `accept` list while the facts agree; the labels were left as written, since a label is changed only when the message's own fields contradict each other, never because of how a key or a system answered.

**Not verified.** 70 of the 78 "same answer" cases beyond the sample; 13 of the 17 overview keys beyond their figures.

**Rule of use.** Run it, read the total and the totals per question type, stop. Grading is done by graders that report counts. The mix is harder than the held-out event's (more rankings, comparisons and overviews, 41% follow-ups), so the raw number will sit lower; report it next to a number reweighted to the held-out mix.

**Baseline: `main` on the unseen event (2026-12-08).** One run of the 360 messages on gpt-6-luna with main's code (this branch is main plus the set), in four parallel parts. Rows that match the reference count as right without a grader on the query and SQL paths (60 answers). The other 300 answers each got two graders working from the blind key, and a third where the two differed (13). The graders are Claude subagents with the rubric of the earlier runs; they reported counts, and no message, key or answer of the set was read in the developing session.

| | Unseen event (360) | Held-out event (120), earlier runs |
| --- | --- | --- |
| Right | 288 (80%) | 97 and 99 (81%, 82%) |
| Partial | 32 (9%) | |
| Wrong | 40 (11%) | |
| Wrong stated as fact | 31 (9%) | 8 to 9% |
| Right, or a question back or plain reply | 290 (81%) | |
| Right, reweighted to the held-out mix of question types | 83% | 81%, 82% |
| Wrong stated as fact, reweighted the same way | 9% | 8 to 9% |

The 95% interval for 288 of 360 is 76 to 84%. The first two graders gave the same grade on 287 of 300 answers (96%).

| Question type | Right | Partial | Wrong | Wrong as fact | Of |
| --- | --- | --- | --- | --- | --- |
| List | 48 (80%) | 6 | 6 | 6 | 60 |
| A fact in notes | 43 (90%) | 3 | 2 | 2 | 48 |
| A stored field | 40 (83%) | 3 | 5 | 4 | 48 |
| Count or sum | 24 (67%) | 5 | 7 | 7 | 36 |
| Overview | 7 (29%) | 10 | 7 | 0 | 24 |
| Comparison | 19 (79%) | 0 | 5 | 5 | 24 |
| Ranking or grouping | 19 (79%) | 2 | 3 | 2 | 24 |
| Yes or no | 18 (75%) | 2 | 4 | 4 | 24 |
| Not stored | 23 (96%) | 1 | 0 | 0 | 24 |
| Small talk | 23 (96%) | 0 | 1 | 1 | 24 |
| Write request | 24 (100%) | 0 | 0 | 0 | 24 |

- By turn: first message 77 of 108 (71%), same topic 98 of 112 (88%), new topic 56 of 68 (82%), refinement 39 of 49 (80%), answer to a question back 18 of 23 (78%).
- Unclear on purpose: 27 of 48 (56%). Shared name 8 of 8, missing referent 8 of 8, two meanings 8 of 11, vague 2 of 10, unclear scope 1 of 11. Messages with no ambiguity: 261 of 312 (84%).
- By kind: follow-up 120 of 148, hard 44 of 59, ambiguous 27 of 48, out of scope 47 of 48, simple 27 of 33, noise 23 of 24.
- By path: lookup 80 of 96, query builder 103 of 132, text-to-SQL 7 of 14, overview 9 of 27, question back 19 of 20, reply 70 of 71. The trace's own check of the decision passed on 344 of 360.

What it says:

- The score holds on an event the code was never tuned on: 80% as run and 83% on the held-out mix, against 81 to 82% on the held-out event. Reading and fixing the held-out event did not inflate its number beyond what one run can show.
- The targets (about 85% right, under 6% wrong stated as fact) are not reached. Wrong stated as fact is 9% here as well.
- Where the misses are, by size: overviews (17 of 24 not right), counts and sums (12 of 36), lists (12 of 60), and messages that are vague or leave the scope open (18 of 21 not right). Text-to-SQL is right on half of its 14 answers.
- Without the overviews the rest is 281 of 336 (84%). The overview number is the least sure one of the table: 13 of its 17 keys were checked on figures only, and an overview has no rows to compare.
- Shared names and missing referents are already right 16 times of 16. The options of branch `chat-options` ask the same question with buttons, so this set will show little gain in right answers from them; their use is that a pick cannot be mistyped.

Cost and speed: 2,951,567 tokens in and 146,185 out, 0.368 USD (0.00102 USD a message; the estimate was 0.55 to 0.75 and the cap 1.0). Median 5.6 s, 90th percentile 10.8 s, longest 35.3 s, with four sessions in parallel. No failed message. Result file `tests/realistic/results/unseen-main-gpt6luna.json`; grades in `tests/realistic/results/grades/store.json`.

Limits: this is one run (two runs of one code differed on 15 of 250 dev messages), so a later version has to beat it by more than about 4 points, or be compared message by message with the sign test of `grade_store.py report`. Work on the weak question types is done on the dev events and the held-out event; this set is only run again to measure.

### Backend hardening (branch `claude/backend-hardening-fbf9e0`)

Everything outside the chat graph; no model was called to build or test it. Offline suite: 958 -> 1061 passed.

- **Auth, off by default** (`auth.py`): an HS256 JWT with `project_id`, `user_id`, `workspace_id` and an expiry, checked against the ids of the request. `PLANZ_AUTH_MODE` is `off`, `warn` (log, let through) or `enforce` (401/403); a typo counts as `enforce`. Applied to `/chat`, `/report`, `/chat/feedback`, the planner routes, the plan router and share-link management; guest pages `/s/{token}` stay open. CORS origins come from `PLANZ_CORS_ORIGINS` (unset: any origin, as before). Off because the system that will call the API, and whether it can sign tokens, is not decided.
- **Limits** (`limits.py`): maximum lengths on every text field, a cap on `/description` tasks (it ran one model call per task with no bound), 60 requests a minute per caller on the routes that call a model, and a 300 s deadline answered with 504. `/report` now accepts only digits as `project_id`: the weekly report wrote the id into its SQL text as sent.
- **Start-up** (`common.py`): the FAISS example indexes are built on first use; importing the agents no longer calls the embedding model (about seven calls before, and a dead key took a router down). A failed build means a prompt without examples, a logged reason and a retry five minutes later. Embedding calls have a 30 s timeout.
- **Cost and feedback** (`llm.py`, `trace_store.py`): a callback on every chat model adds tokens and an estimated cost (`PLANZ_LLM_PRICES`) to the trace span it runs in, with no change to any graph file; `GET /traces/usage` sums them. `/chat` returns a `trace_id`, `POST /chat/feedback` stores a thumbs up or down, and traces older than 90 days are deleted.
- **Deploy**: the image installs `requirements-lock.txt` like CI, the compose health check runs on Python (the slim image has no `curl`), the image tag must be named (`PLANZ_IMAGE_TAG`), `sql_agent.log` goes to the mounted log directory, and the MySQL pool pings and recycles its connections.

Not verified: the image was not built (no Docker daemon on the dev machine), and `enforce` has not met a real caller.

### Options the user picks instead of a typed reply (2026-12-08, branch `chat-options`)

**Why.** A question back in words needs a second typed message, and that one can be open again ("the other Mai") or name something the event does not have. Where the candidates are already known from the data, the chat now returns them as `options`: the page shows buttons, a click comes back as a key, and the server applies what that option meant when it was offered. The model reads nothing on a click except the rows it writes the answer from.

**Where options come from** (`choices.py`; never from the model):

- **A name several rows share** (person, category, milestone, role): the query builder's `Unresolved` now carries the candidates as data (`open_name()`), so the rule that asked "which one" becomes a question with one option per candidate and the number of rows behind each. Code writes the question; the answer-writing call is gone for this case. Mode `required`.
- **A name nothing has, with a few spelled close to it** (`near_labels()`, ratio 0.75 on the whole label and on each word): the answer stands and the close ones are offered under it. Mode `suggested`.
- **Other items a lookup's words fit**: the sentence "if you meant ..." becomes buttons that carry the item's id; a click reads that one item, with no search and no decision step.
- **A question the model asked back** while the message holds a first name several people share: the people are offered beside it, and a click sends the full name on as the reply. When grounding did not read the name (it skips a common word that opens the sentence, as in "Minh sao roi?"), the people the question itself names in full are offered instead (`for_named()`); each is matched against the event's people, so a name the model made up is never a button.

**Rules.** At most 6 items (more is a list, and the old question in words stands). Options are saved with the turn's state, so they are open for the next turn of that conversation only; any other message closes them and a late click gets 409. A typed number or the exact label counts as a click. A pick that cannot be applied any more (the row changed) is answered as its label typed, never as an error. `accept_options` in the request tells the server the client draws buttons; without it the same question arrives as a numbered list in `message`, so the current frontend is unaffected. `PLANZ_CHAT_OPTIONS=0` turns the whole thing off.

**For the eval.** Two new values of the trace's `path`: `options` (counted with questions back, where the same case was `builder` before) and `choice`. So "wrong stated as fact" no longer counts a question back that the builder path produced; compare runs across this change with that in mind.

**Test page.** `demo/chat/` (plain HTML, CSS, JavaScript; mock mode needs no server) and `tests/realistic/chat_server.py`, which runs the real `/chat` on a SQLite sample event with a spend cap.

**Checked offline:** 1383 -> 1415 tests (32 new: the four sources, picks by key, by number and by label, closed and foreign ids, a pick that no longer applies, the endpoint's 409 and 422, and the four fixes below).

**First try with a real model (2026-12-08).** `tests/realistic/chat_server.py` on the dev2 event with gpt-6-luna, 16 short conversations sent by a script: six questions with a first name two people share (click, typed number, typed label, a client without `accept_options`, another question in between, a vague message), a shared role, three misspelt names, two lookups and four controls. Run before the fixes, then again after them.

| | Before | After |
| --- | --- | --- |
| Shared-name questions that came with options | 3 of 6 | 6 of 6 |
| Picks answered with the right figure (checked against the database) | 3 of 3 | 5 of 5 |
| Answer names the person picked | no ("Minh con 26 viec") | yes |
| Reply language after an English question and a picked name | Vietnamese | English |
| Options show what tells the names apart | 2 of 3 | 6 of 6 (the role) |
| A late pick of closed options | not reached | 409 |
| Controls with no option (full name, unique name, no name, greeting) | 4 of 4 | 4 of 4 |

What the real model showed that the scripted one could not:

- **Half of the questions back had no options.** Grounding skips a name that is also a common word when it opens the sentence, so the model asked on its own and `for_people()` had nothing to offer. Fix: the people named in full in the model's question are matched against the event (`for_named()`).
- **The answer to a pick did not say who was picked.** The writer got the question as first asked. Fix: the open name in the question is replaced by the picked label (`asked_about()`), also when the model's rewording held another candidate's full name.
- **A picked name switched the language.** A Vietnamese name alone reads as Vietnamese. Fix: a pick keeps the language of the turn that offered it.
- **Options of the builder path had no second line.** Fix: the person's role is shown when no row count is known.

Still open: the builder offers everyone whose name holds the word (four people for "Minh", two of them by a middle name) while a question back names the two whose first name it is. The wider list is kept, because first and last name are not entered the same way by every user. The "close spelling" and "other items" sources did not fire in this try: the model corrected the three misspelt names itself and the two lookups had one item each, so those two sources are covered by unit tests only.

Cost: 44 requests, 0.044 USD for the two runs together (cap 0.10).

**The unseen event on this branch (2026-12-08).** One run of the 360 messages on gpt-6-luna with this branch merged with `unseen-eval` in a local tree, graded like the baseline of `main` (rows on the query and SQL paths, two graders from the blind key for the rest, a third for the 9 they split on; counts only were read). The eval sends no `accept_options` and cannot click, so it sees an options turn as a question with a list.

| | `main` | This branch |
| --- | --- | --- |
| Right | 288 (80%) | 297 (82%) |
| Partial | 32 | 29 |
| Wrong | 40 | 34 |
| Wrong stated as fact | 31 (9%) | 25 (7%) |
| Right, reweighted to the held-out mix | 83% | 85% |

- Message by message: 20 became right and 11 became not right; sign test p = 0.15. Only 85 of the 360 answers are word for word the same in the two runs, so this is the size of two runs of one code, not a gain to claim. What it does show is that options cost nothing: no question type lost more than one message.
- Options came with 13 answers (9 questions back, 4 lookups): all 8 shared-name messages, 2 with two meanings, 3 plain ones. 11 of the 13 are right, and the same 11 were right on `main`, so the right answers did not come from the options.
- By question type, `main` -> branch: comparison 19 -> 22 of 24, lists 48 -> 50 of 60, overview 7 -> 9 of 24, yes or no 18 -> 19, a fact in notes 43 -> 42 of 48, the rest the same or one more. Vague and open-scope messages are unchanged (3 of 21).
- No turn took the `options` path (a name the builder leaves open): on this event the model asked back itself each time, and the people were offered beside its question.
- Cost 0.364 USD (cap 0.50), median 6.4 s, 90th percentile 17.7 s (main: 5.6 s and 10.8 s; one run each, four in parallel), no failed message. Result file `tests/realistic/results/unseen-options-gpt6luna.json` and the grades are kept on branch `unseen-eval`.

**Not verified:** what a pick does to the next answer on an eval set (the eval cannot click; the 5 picks of the try above are the only ones run with a real model). A real page has not called the endpoint yet. The slower 90th percentile is one run and has not been looked into.

### One error shape and a look at the slower run (2026-12-08, branch `error-shapes`)

**Error bodies.** The API sent three shapes: `{"error", "message"}` for model errors and 504, `{"detail": text}` for other errors, and FastAPI's list for 422. Every error now carries `{"error": code, "message": text, "detail": as before}` (`modules/services/errors.py`, installed in `app.py`; the 504 of the deadline uses it too). `detail` stays, so a client written against the old bodies keeps working; headers such as `Retry-After` are kept; a 422 names the fields in `message` and no longer echoes the input back. Checked by 5 new tests (1421 -> 1426 passed).

**Why the options run was slower** (median 6.4 s and 90th percentile 17.7 s against 5.6 s and 10.8 s on main). Read from the two result files by path, no paid call: the slowdown is on every path, including the ones the options code does not touch (overview median 5.6 -> 11.4 s, text-to-SQL 11.7 -> 17.2 s, reply 2.4 -> 2.7 s), while the tokens per run are the same (0.368 and 0.364 USD). So the model API was slower during that run (two hours later); it is not the code. The options code adds work only on a question back, and that path stayed short (median 4.0 s).

### Why the unseen event scores 80%: causes (2026-12-08, branch `quality-85`)

Read without opening the unseen set's messages: its counts per question type and per ambiguity label, counts of trace fields (path, first and final action, whether a reading was shown) per type and grade, and the misses of the readable sets (dev2, held-out, the 40 extra messages). The unseen set is slightly less clean for the trace counts.

| Group (unseen, main) | Right | Of |
| --- | --- | --- |
| Vague or open-scope messages, any type | 3 | 21 |
| Overview, clear message | 6 | 17 (10 partial) |
| Count or sum, clear message | 21 | 25 |
| Everything else | 258 | 297 (87%) |

1. **The tuning sets hardly have these messages.** Overviews: 3 of 489 readable messages against 24 of 360 unseen; vague: 2 against 10; open scope: 11 against 11. The harness was never tuned on them.
2. **Unclear messages are answered as if clear, and the reading is not said.** 20 of the 21 are first messages; 2 were asked back (both right). The rest went to an overview (6, all wrong), a lookup (3), SQL (2) or the builder (8). None showed the reading it took: the reading line is only added when a question back is turned into an answer. Readable examples: "any news?", "sao r a", "co gi ko a" answered with a full overview or a count per person; "con bao nhieu tien" and "con bao nhieu viec chua xong" after a turn about one part answered for another scope without saying so.
3. **An overview of a part of the event lacks half its figures.** `scoped_overview()` gets only the part's open tasks: no done of total, no budget or spending for a category, no due date for a milestone ("the part has none"). "Phan giai thuong the nao roi" got the open tasks only, and the answer said the data does not show the total.
4. **An overview gives verdicts and advice the figures do not carry.** "On track?" got a verdict where the data only shows status; "who should I chase first" got a list of tasks, not people ranked by open and overdue work.

Counts and sums on clear messages are 84% right: their low score is cause 2, not the builder.

### Fixes for the four causes (2026-12-08, branch `quality-85`)

Each fix is a rule for a kind of message, not for one message; code writes what must be there every time.

- **Cause 2, vague first messages.** `grounding.vague()`: a message made only of words that name no topic ("sao r a", "any news?", "check giup e"), with nothing grounded and no earlier data turn. Code asks which part of the event, without a model call, with the parts the data has something for as options (`choices.for_topics`: overall status, the asker's own tasks, budget, deadlines in the next 7 days, each with its figure). On all 529 readable messages it fires on the 4 vague first messages of the extra set and nowhere else (one more match is a fourth turn, which the rule skips).
- **Cause 2, open-scope follow-ups.** A count, total or breakdown after a turn about one part, naming no part of its own (`chat_action.other_scope`): the answer opens with the reading taken ("Minh hieu cau nay la: ...") and offers the other scope (the whole event, or that part again) as one suggested option, with its figure; without buttons, a closing line names it. On the SQL path only the reading line is added.
- **Cause 3, overview of a part.** `overview.part_figures`: done of all the part's tasks (the builder's count by status), the budget, spending and what is left for a category, the due date and days left for a milestone. `overview.status_line` writes the base figures as the first line of every overview, for the event or the part; the writer is told not to repeat them. A period that starts today or earlier ("tu gio den cuoi tuan") counts open tasks due by its end, overdue ones included: they are the work most in need of a push and were left out.
- **Cause 4, verdicts and advice.** "Co kip khong / on track / on ko": a fixed last line says the figures show status, not a forecast (`verdict_note`), and the writer may not judge. "Who should I chase" and "anyone carrying too much": code ranks people (overdue plus due in 7 days, or open tasks; ties with the third kept) and writes the ranking under the status line (`ranking_point`, `ranking_line`). The cues fire on 4 and 2 readable messages, all of that kind (two misfires, "remind me what size" and "nhieu viec qua han", were fixed first).

Unit tests: 1450 pass (new: vague detection, topic options and a typed pick, open-scope reading and option, part figures, status line in both languages, rankings with ties, the period rule, the cues on readable misses).

A first run of the 40 extra messages on the branch (0.04 USD, before the ranking line, the period rule and the wider verdict cue were added): the 4 vague first messages were asked back with options; every overview opened with the code line; "on track" and "co kip ko" ended with the fixed line; "gio tong the dang on ko em" was still judged by the writer ("chua the xem la on"), and "tu gio den cuoi tuan nen giuc ben nao truoc" left out the overdue work and listed tasks instead of people. Both led to the last three fixes above.

A second run of the extra set with those fixes: all 4 vague first messages asked back; "tu gio den cuoi tuan nen giuc ben nao truoc" ranked the two people with the most overdue or soon-due work, as in the answer key.

**Probe set** (`tests/realistic/probe/`, 60 readable messages on dev2 and held-out events, one per kind the fixes cover: vague, open scope, part overview, verdict, advice). Same messages, gpt-6-luna, two Claude graders per answer and a third on disagreement:

| Code | Right | Partial | Wrong |
|---|---|---|---|
| main (f84bf72) | 37 (62%) | 16 | 7 |
| branch, first version | 44 (73%) | - | - |
| branch, with ranking line, period rule, wider verdict cue | 47 (78%) | 5 | 8 |

main to the last branch run: 13 won, 3 lost (q04-t2, q08-t1, q19-t2, each a different spec from the model on an unchanged path), sign test p = 0.021. Part overviews: 8 then 16 right of 22.

**dev2 and held-out** (one run each, code before the last fix that stops a dropped period from being put back): dev2 106/119 (89%), wrong stated as fact 6 (5%), right or safe 92%; held-out 105/120 (88%), wrong stated as fact 5 (4%), right or safe 89%. The last two main runs were 108, 110 and 109, 106, so neither set moved beyond run-to-run noise; two held-out losses came from the put-back period and are fixed (unit-tested only on those two).

**Unseen, once, on the final branch code** (360 messages on events never read or tuned on; graded by two Claude graders and a third on 22 disagreements; only totals and per-type counts read):

| Run | Right | Partial | Wrong | Wrong stated as fact | Right or safe |
|---|---|---|---|---|---|
| main (baseline) | 288 (80%) | 32 | 40 | 31 (9%) | 290 (81%) |
| + options (PR 12) | 297 (82%) | 29 | 34 | 25 (7%) | 299 (83%) |
| quality-85 branch | 299 (83%) | 25 | 36 | 31 (9%) | 304 (84%) |

main to branch: 26 became right, 15 became not right, p = 0.117; options to branch is within run-to-run spread (11 messages, 3.1%). Overview is the one type that moved: 7, 9, then 16 right of 24 (overview path 9/27, 15/29, 19/27). Every other type stayed within 2 either way. The 85% target is not reached (83%), and wrong stated as fact is 9%, above the 6% target; the remaining misses sit in group_rank, count_sum, lookup_field and the SQL path, which this round did not touch.

Spend for this round: 0.90 USD in total (unseen 0.37). Before unseen: 0.53 USD (two extra runs, three probe runs on both sets, dev2 and held-out). Latency per message: dev2 median 5.9 s (p90 14.2 s), held-out 6.3 s (15.7 s); on the probe set main 6.7 s (13.5 s) and branch 7.0 s (14.9 s), so the fixes add about 0.3 s at the median.

### Whose tasks, which team, and filters carried over (2026-12-09, branch `quality-scope`)

The 41 answers graded partial or wrong on dev2, held-out and the probe set (quality-85 runs; unseen not read) fall in five groups: whose tasks / which team (about 8), filters carried from the previous turn (about 6, most of them wrong stated as fact), asking back at the wrong time (about 9), SQL definitions and filters (about 8), notes read incompletely (about 7). This round fixes the first two with general rules (README, chat section):
- One person's tasks in both parts carry a `part` column (leads / helps) and the counts of each; the answer gives them apart. An overview of one person is the work they lead.
- `role` takes several values ("A | B"); a team word is every role that covers it, never title words or a question back.
- A deadline window from today on is dropped from overdue or late tasks; an empty result with filters copied unchanged from the previous turn runs again without them and says both readings.

Runs on gpt-6-luna, same messages, two Claude graders per answer and a third on disagreement (graders agree on 95% of answers):

| Set | quality-85 | quality-scope | wrong stated as fact | sign test |
|---|---|---|---|---|
| dev2 (119) | 106 (89%) | 106 (89%) | 6 -> 6 | 4 up, 4 down, p = 1.000 |
| held-out (120) | 105 (88%) | 106 (88%) | 5 -> 7 | 7 up, 6 down, p = 1.000 |
| probe (60) | 47 (78%) | 53 (88%) | 3 -> 1 | 8 up, 2 down, p = 0.109 |

What moved, read answer by answer:
- Fixed by the new rules: "task cua e" (3 led, 10 helped, said apart), "cap nhat phan viec cua HR" and its follow-up "con bn viec qua han" (both HR roles: 3 overdue), "tien do viec cua anh Khoa" (19 led, not 54), "media team" and "ai tre nhieu nhat" (both media roles instead of a question back), "are we fine for the 16th" (whole event).
- The two rules for empty results did not fire on any of the 299 messages: this time the model did not carry the period into "viec toi dang tre", and "viec em phu ma qua han" had a window starting today (now also dropped: the rule takes a start of today or later). They are covered by unit and agent tests only.
- Became not right, none on code this round changed: "tinh ca may viec tre cua e" (the model dropped the "to Sunday" end date; the split line was right), "qua voi truyen thong ben nao over" (the writer called 6.7m more than 16.9m), and five lookup or reply answers that change between runs of the same code.
- Not fixed: "ben dia diem cham hon khong" (the high-priority filter carried over still returns numbers, so the empty-result rule cannot see it).

dev2 and held-out stay within run-to-run spread; the probe gain (p = 0.109) is not significant on its own. Spend: 0.329 USD (cap 0.496), 299 messages. Latency: dev2 median 4.6 s (p90 10.0 s), held-out 5.0 s (10.3 s), probe 5.1 s (9.4 s). Result files `tests/realistic/results/qs-*.json`; unseen not run (it has been used three times; a new unseen set should give the final number).

### Asking back only when needed, "late", SQL that keeps the spec's filters (2026-12-09, branch `quality-ask-sql`)

Groups 3 and 4 of the 41 failures above, fixed with general rules:
- A question back on a name several people share, on a follow-up of a task or expense question, becomes the previous question for that name: the builder answers for each (`chat_action.namesake_follow_up`, trace `clarify_to_each`). The same line in the prompt had been tried before and the model kept its question.
- Prompt: never clarify what one answer can cover for every reading (items counted or named together, a person with one matching item, people sharing a name); the lookup lists the other candidates its words fit.
- "late" with no word of finished work is overdue (`chat_action.late_means_overdue`, trace `late_as_overdue`); the prompt's status wording and Vietnamese list say the same.
- "leave out anything deleted" is no longer a row to exclude (`checks._LEAVE_OUT_DELETED`): it sent a category question to text-to-SQL.
- Model-written SQL is checked for the category, milestone, priority, role and status the spec read; a missing one gets one more try that names it (`chat_action.sql_misses`, trace `sql_missed`).

Runs on gpt-6-luna, same messages and graders as the round before:

| Set | quality-scope | quality-ask-sql | wrong stated as fact | sign test |
|---|---|---|---|---|
| dev2 (119) | 106 (89%) | 106 (89%) | 6 -> 7 | 5 up, 5 down, p = 1.000 |
| held-out (120) | 106 (88%) | 103 (86%) | 7 -> 8 | 4 up, 7 down, p = 0.549 |
| probe (60) | 53 (88%) | 53 (88%) | 1 -> 0 | 2 up, 2 down, p = 1.000 |

No gain; every set is within run-to-run spread. Read answer by answer:
- Became right: "con Tuan thi sao" (answered for both Tuans; the model wrote the query itself, the code rule did not need to fire), "co cai nao tre ko" (overdue, not finished-late), "ben dia diem cham hon khong", "Ben tai tro con bao nhieu tien" (asked back as wanted).
- The rules fired: the window rule twice ("viec toi dang tre", "viec em phu ma qua han"; both right), the SQL filter check twice (no grade change). `clarify_to_each` and `late_as_overdue` did not fire: the model followed the new prompt wording first.
- Became not right because of the new prompt line: "Ao TNV den dau roi" (both tasks listed; the message accepts only a question back) and "what's Tuan got to do before rehearsal" (answered for both Tuans, but with "rehearsal" as title words, so nothing found).
- Became not right for other reasons: "which technical jobs are already late" (this run the spec put "technical" in title words instead of the category; the deleted-cue fix did keep it off text-to-SQL), "phan speech cua sep" (asked between two CEO tasks), "moc quyet toan cach Tet" (the test database's quirk with an unknown column), "are we fine for the 16th" (one milestone again), and lookups that change between runs.

Spend: 0.342 USD (cap 0.496), 299 messages. Latency: dev2 median 5.0 s (p90 9.5 s), held-out 4.9 s (10.0 s), probe 5.0 s (9.3 s). Result files `tests/realistic/results/qa-*.json`.

### Final-answer evaluation v2 and bilingual behaviour contract (2026-12-09)

Implemented by ChatGPT for handoff to Claude; first executed by Claude the same day (below). No new model run, regrading, benchmark score, latency measurement or API
spend. The changes do not modify chatbot prompts, routing, SQL generation or existing
`quality-ask-sql` edits. Legacy score files and the existing grade store are untouched.

Files and purpose:
- `tests/realistic/answer_eval.py`: standalone standard-library offline CLI (`prepare`,
  `sheets`, `merge`, `report`). It reviews every final answer, preserves full conversation
  context, and separates content/language/interaction from row matching and task resolution.
  Blinded bounded sheets, two matching reviewers/third on disagreement, explicit pending
  reference issues, rubric/context-sensitive cache keys and a separate v2 store. Paired
  comparisons require identical questions/references and never treat missing grades as safe.
- `tests/realistic/behaviour_contract.example.json`: reviewed-before-use authoring template,
  general behaviour taxonomy, equivalent/contrast family definitions and a human task-study
  protocol. No real user logs have been collected and no new gold dataset has been generated.
- `tests/test_answer_eval.py`: offline contract tests written but not run. Covers matching
  rows with a false final reply, language errors, unsupported claims on all paths, missing
  reviews, history/cache identity, immutable inputs, independent vote handling and report
  denominators; includes CLI workflow components and sheet partitioning.
- `README.md`: metric definitions, commands, limitations and the full test/regrading handoff.
  `grade_store.py` and `e2e_real.py`: docstring notices only; legacy behavior is unchanged.

Claude test order (not performed here):
1. Focused offline tests: `PLANZ_LIVE_EVAL=0 PLANZ_CHAT_SEMANTIC=0 venv/bin/python -m pytest -q -m 'not live' tests/test_answer_eval.py tests/test_grade_store.py`.
2. Full offline regression suite: `PLANZ_LIVE_EVAL=0 PLANZ_CHAT_SEMANTIC=0 venv/bin/python -m pytest -q -m 'not live' tests`.
3. Prepare v2 packets from existing qs/qa dev2 outputs; review all final replies twice and
   adjudicate differences. Run no chatbot or API for this step. Record coverage, strict
   correctness, data-row match, each language, unsupported claims, unnecessary clarification
   and resolved turns. Review reference conflicts independently; do not relax them to fit
   one version. Use a new v2 baseline, not a direct comparison with legacy 83%.
4. Label development cases using the contract; verify paired languages, ownership, context
   reset/correction, date semantics, negation and answerability. Author expectations before
   exposing model outputs. Check equivalent and contrast families on different events.
5. Only after these steps, design a fresh event/participant/family split and live run with
   a fixed configuration and separate spend approval. Whole-task completion and clustered
   uncertainty require further work; this implementation does not claim either.

Interpretation corrections: 85% was an estimated engineering milestone, not a measured user
acceptance threshold. 95% is an ambition, not a promise or a substitute conditional metric.
Holdouts do not expire after exactly three runs; adaptive use of their scores can bias
selection. Rows matching references and agreeable model graders do not certify the full
user-visible answer or bilingual usability.

**First execution (2026-12-09, Claude).** Steps 1 to 3 run; no chatbot run and no API spend.
- Tests: `tests/test_answer_eval.py` + `tests/test_grade_store.py` 33 passed; full offline suite 1494 passed, 89 deselected (live). No file was changed to make them pass.
- Packets from the saved `qs-*`/`qa-*` runs, reference date 2026-12-03: dev2 234, held-out 236, probe 108 distinct final answers (probe with its answer key), 30 sheets of 20.
- Two blind passes. 38 sheets were graded by Claude subagents, then the Claude usage limit stopped the rest; the other 22 sheets were graded in separate ChatGPT web chats (3 of pass A, 19 of pass B). One Claude vote broke the accepted-type rule (probe k0035) and was left out, so that answer has one vote.
- Agreement on all eight fields: 431 of 577 answers. On content alone: Claude + Claude 211 of 220 (96%), Claude + ChatGPT 211 of 297 (71%), ChatGPT + ChatGPT 58 of 60. ChatGPT is the stricter grader: of the mixed pairs, 79 answers Claude called right are partial for ChatGPT, and ChatGPT marks 90 unsupported claims that Claude does not.
- Read on a sample: most of those flags are true details the reviewer cannot check (number of expenses behind a total, the venue, a category's budget), because a case carries only the reference rows and not the event data. The packet has a gap, not the answers: until reviewers get the event data, "unsupported" mixes "false" with "not in the reference".
- Pending after two passes: dev2 44, held-out 64, probe 43 cases (disagreement 126, reference issue 24, one vote 1). Rates over the settled cases are not reported as scores: the settled cases are the ones both graders found easy, so the rate would be biased upward.

**Second run with event data (2026-12-09, Claude driving ChatGPT web).** `prepare --data name=path` now copies the event JSON into every sheet (checked by hash; part of each vote's key), and `unsupported_claim` means "contradicts the event data or the conversation, or is not in them". 3 tests added (36 pass; full offline suite pass, see below). Same 578 answers, 60 sheets, both passes in fresh ChatGPT web chats with the sheet, template and event data pasted as text (file uploads hit ChatGPT's limit), third ChatGPT review for the 36 that still differed. No chatbot run, no API spend.
- Agreement on all eight fields: 538 of 578 (was 431 of 577 without event data); content 554, unsupported claim 569. Both passes are the same model (ChatGPT), so part of the gain is shared bias, not only a better sheet.
- Pending after three reviews: 22 of 578 (reference issue 18, disagreement 4).

| Run | Strict right / reviewed | Over all cases | Resolved | Unsupported claims | Unneeded clarifying | rows_ok |
|---|---|---|---|---|---|---|
| qs dev2 | 93/115 (81%) | 93/119 | 80/115 | 3 | 2 | 71/87 |
| qa dev2 | 94/117 (80%) | 94/119 | 80/117 | 4 | 4 | 72/87 |
| qs held-out | 94/115 (82%) | 94/120 | 81/115 | 8 | 1 | 66/89 |
| qa held-out | 88/114 (77%) | 88/120 | 77/114 | 11 | 2 | 64/89 |
| qs probe | 48/56 (86%) | 48/60 | 40/56 | 2 | 0 | 11/46 |
| qa probe | 49/59 (83%) | 49/60 | 41/59 | 3 | 0 | 12/46 |

- qs to qa paired (strict right): dev2 +6 / -7, held-out +5 / -10, probe +2 / -3. `quality-ask-sql` (qa) does not beat `quality-scope` (qs) on this measure; held-out is worse by 6.
- By language (strict right / reviewed, qs then qa): dev2 vi 40/52, 40/51; vi without accents 27/34, 27/34; mixed 13/14, 14/14; en 13/15, 13/18. Held-out vi 47/53, 43/53; no accents 25/31, 23/31; mixed 7/13, 8/12; en 15/18, 14/18. Mixed-language held-out questions are the weakest slice.
- Every case is "unlabelled" for behaviour: the behaviour contract is still a template; no case carries a behaviour or family label yet.
- These are v2 numbers with a new grader; do not compare them with the legacy 83%.

## Numbers for reports

Everything measured since v1 in one place. The sections above say what each change was; `tests/realistic/run_table.py` prints the per-run table again from the files in `tests/realistic/results/`.

### Prices and models

| Model | Used for | USD per 1M input / output tokens |
|---|---|---|
| gpt-4o-mini | v1 everywhere; shuts down 2027-01-14 | 0.15 / 0.60 |
| gpt-6-luna | `/chat` and the planning agents since Dec 2026 | 0.10 / 0.50 |
| Claude (Sonnet agents) | grading only, not part of the product | not counted in the API spend below |

One chat message on gpt-6-luna: about 7,500 to 7,900 input and 500 to 540 output tokens over all its model calls, about 0.0010 USD (1.0 USD per 1000 messages); it was 0.0006 to 0.0007 USD before lookup, reasoning and the overview. The small "whose rows" call is about 0.00004 USD; one action-step call with reasoning low about 0.0006 USD.

### Accuracy over time (`/chat`, share of messages graded right)

Graders changed (gpt-5.4 for the first two rows, then Claude with one rubric, then two Claude graders per answer from "Part A" on), so compare neighbours, not the ends.

| Stage (date) | dev, 250 (tuned on) | dev2, 119 (tuned on from Gate A) | held-out, 120 (not tuned on until the last row) |
|---|---|---|---|
| v1 flow, gpt-4o-mini (2025; scored 2026-12) | 20% | - | - |
| Query builder, gpt-4o-mini | 37% | - | - |
| Action flow, gpt-4o-mini | 52% (131) | - | - |
| Action flow, gpt-6-luna | 79% (198), then 82% (205) after fixes | - | 60% (72) |
| Harness: grounding + checks (two runs) | 89% (223, 224) | 72% (86, 85) | 68% (81) |
| + ask-or-answer rule | 88% (218, 221) | - | 69% (83) |
| Gate A: find then read + whose rows | - | 82% (97; 87 before) | 74% (89; 82 before) |
| Final gate: reasoning low + capability table + overview | - | 84% (100; 98 before) | 80% (96; 91 before); the same answers graded again later: 102 |
| Steps 1 to 3 (two runs on dev2) | - | 86%, 87% (102, 104) | 82% (99; 102 before) |
| A2 + SQL writer (two runs) | - | 92%, 90% (109, 107) | not scored yet |
| B: second person, left-out title, two specs (two runs) | - | 91%, 91% (108, 108) | 81%, 82% (97, 99); the steps-1-to-3 run graded in the same round: 80% (96) |
| Held-out failures read and fixed (two runs) | - | 91%, 92% (108, 110) | 91%, 88% (109, 106); tuned on from here, so not an unseen-event number |

Other sets: 30 reworded dev messages 70% (21) against 83% (25) for their originals (harness); 40 extra messages (write requests, not stored, overview, advice) 32 then 33 right, advice 1 then 3 of 6.

Targets on unseen events: about 85% right, under 6% wrong stated as fact, questions back on clear messages under 3%.

### Wrong stated as fact, right or safe, questions back

| Stage | dev2 | held-out |
|---|---|---|
| Before Gate A | wrong stated as fact about 15% (both sets together) | |
| Gate A | 7 (6%) | 14 (12%); both sets 9% |
| Final gate | 8 (7%) | 12 (10%); both sets 8%; right or safe 85% |
| Steps 1 to 3 | 9, 10 (8%); right or safe 89% | 11 (9%); right or safe 85% |
| A2 + SQL writer | 6, 6 (5%); right or safe 93%, 91% | not scored yet |
| B | 5, 5 (4%); right or safe 92%, 92% | 10, 11 (8%, 9%); right or safe 84%, 84% |
| Held-out failures read and fixed | 8, 5 (7%, 4%); right or safe 91%, 93% | 2, 7 (2%, 6%); right or safe 94%, 91% (tuned on) |

Questions back on clear messages: 16 of 216 before reasoning, 2 of 216 with reasoning low (final gate).

### Speed (seconds per chat message, gpt-6-luna)

| Stage | median | p90 |
|---|---|---|
| Action flow / harness (dev) | 2.7 to 3.1 | 5.4 to 6.2 |
| Harness on dev2 / held-out | 3.3 / 2.8 to 3.4 | 7.5 to 9.5 / 6.7 to 8.7 |
| Gate A (find then read) | 4.2 / 4.0 | 9.9 / 9.2 |
| Final gate (reasoning low) | 5.6 / 5.6 | 13.3 / 12.3 |
| Steps 1 to 3 | 5.6, 5.5 / 5.3 | 11.1 / 10.8 |
| A2 + SQL writer (dev2) | 5.4, 5.2 | 11.1, 11.4 |
| B (dev2) | 5.7, 5.5 | 11.0, 10.2 |
| A2 + B (held-out) | 5.8, 5.4 | 14.2, 10.9 |
| Held-out failures read and fixed (dev2 / held-out) | 5.1, 5.1 / 5.0, 5.0 | 9.6, 9.9 / 9.6, 10.5 |

By path (dev2, steps 1 to 3): reply 2.6 s, question back 2.9 s, lookup 5.3 s, overview 7.6 s, text-to-SQL 8.4 s (10.0 s after A2), builder 9.3 s. v1 on gpt-4o-mini: median 5.3 s, p90 14.7 s. Reasoning low on the action step costs about 1.5 s at the median and 3 s at p90; `PLANZ_CHAT_ACT_EFFORT=none` turns it off.

### How much a measurement moves on its own

- Two graders (Claude Sonnet) agree on 94% of answers (405 of 433); 95% (851 of 894) with the last round.
- The same answers graded in two rounds: 96 then 102 right of 120 (held-out), 100 then 98 of 119 (dev2).
- Two runs of the same code on dev2: 102 and 104 right, 8 messages (7%) right in one and not in the other; A2 code: 109 and 107, 6 messages. On dev (harness): 15 of 250.
- The action step alone, same prompt twice: another action for 6% of messages before A2, 4% after.
- Only about a quarter of the answers have the same text in two runs (30 of 119).

### API spend (OpenAI, USD)

| What | USD |
|---|---|
| All runs of the chat-quality branch up to the harness results | about 4.5 |
| Plan "find then read, whose rows, reasoning, capability table" incl. Gate A and the final gate | about 1.76 (of it 0.22 on a damaged run, 0.04 on runs stopped early) |
| Steps 1 to 3 and their gate | about 0.52 |
| Part A (second run, action stability) | 0.33 |
| A2 + SQL writer (stability, two runs) | 0.40 |
| B (action stage, two runs) | 0.34 |
| Held-out with A2 + B (two runs) | 0.27 |
| Held-out failures read and fixed (action stage on three sets, four runs, three sessions rerun) | 0.88 |
| Dependency upgrade: 10 dev2 messages on the new library versions | 0.01 |
| quality-85 round (extra, probe, dev2, held-out, unseen) | 0.90 |
| quality-scope: dev2, held-out, probe | 0.33 |
| quality-ask-sql: dev2, held-out, probe | 0.34 |

Typical run costs on gpt-6-luna: 250 dev messages 0.18; 120 held-out 0.11 to 0.125; 119 dev2 0.12 to 0.126; action step alone on dev2 0.03 (reasoning off) to 0.077 (reasoning low).

### Every saved run

Columns: grades as stored in the file at the time, or from the grade store; cost from the tokens in the file at the prices above. Files named `action-*`, `v1-*` and `heldout-gpt6luna-before` were made before traces existed (path "-").

| run file | messages | right | wrong stated as fact | grades from | median s | p90 s | input tokens / msg | output tokens / msg | run USD | USD per 1000 msgs | paths |
|---|---|---|---|---|---|---|---|---|---|---|---|
| a2-dev2-run1-gpt6luna.json | 119 | 109 (92%) | 6 (5%) | store | 5.4 | 11.1 | 7895 | 535 | 0.126 | 1.06 | lookup 48, builder 34, reply 19, sql 13, clarify 5 |
| a2-dev2-run2-gpt6luna.json | 119 | 107 (90%) | 6 (5%) | store | 5.2 | 11.4 | 7823 | 528 | 0.124 | 1.05 | lookup 48, builder 32, reply 20, sql 14, clarify 4, overview 1 |
| a2b-heldout-run1-gpt6luna.json | 120 | 97 (81%) | 10 (8%) | store | 5.8 | 14.2 | 8570 | 590 | 0.138 | 1.15 | lookup 52, builder 33, reply 21, sql 8, clarify 4, overview 2 |
| a2b-heldout-run2-gpt6luna.json | 120 | 99 (82%) | 11 (9%) | store | 5.4 | 10.9 | 8524 | 550 | 0.135 | 1.13 | lookup 54, builder 32, reply 20, sql 8, overview 3, clarify 3 |
| hfix-dev2-run1-gpt6luna.json | 119 | 108 (91%) | 8 (7%) | store | 5.1 | 9.6 | 8202 | 524 | 0.129 | 1.08 | lookup 50, builder 45, reply 20, clarify 3, sql 1 |
| hfix-dev2-run2-gpt6luna.json | 119 | 110 (92%) | 5 (4%) | store | 5.1 | 9.9 | 8289 | 524 | 0.130 | 1.09 | lookup 48, builder 45, reply 20, clarify 4, sql 2 |
| hfix-heldout-run1-gpt6luna.json | 120 | 109 (91%) | 2 (2%) | store | 5.0 | 9.6 | 8200 | 551 | 0.131 | 1.10 | lookup 47, builder 37, reply 21, clarify 8, sql 4, overview 3 |
| hfix-heldout-run2-gpt6luna.json | 120 | 106 (88%) | 7 (6%) | store | 5.0 | 10.5 | 8228 | 565 | 0.133 | 1.11 | lookup 49, builder 35, reply 20, clarify 7, sql 6, overview 3 |
| action-gpt4omini.json | 250 | 131 (52%) | 0 (0%) | file | 3.3 | 8.6 | 4536 | 311 | 0.217 | 0.87 | - 250 |
| action-gpt6luna-v3.json | 250 | - | - | - | 2.6 | 5.5 | 4726 | 259 | 0.151 | 0.60 | - 250 |
| action-gpt6luna-v4.json | 250 | - | - | - | 2.8 | 5.9 | 4738 | 264 | 0.152 | 0.61 | - 250 |
| action-gpt6luna.json | 250 | 198 (79%) | 0 (0%) | file | 2.7 | 5.8 | 4766 | 284 | 0.155 | 0.62 | - 250 |
| askrule-gpt6luna-dev-run1.json | 250 | 218 (87%) | 19 (8%) | file | 3.1 | 5.9 | 5890 | 249 | 0.178 | 0.71 | builder 188, reply 30, sql 18, clarify 14 |
| askrule-gpt6luna-dev-run2.json | 250 | 221 (88%) | 18 (7%) | file | 3.1 | 6.2 | 5803 | 240 | 0.175 | 0.70 | builder 186, reply 29, clarify 18, sql 16, legacy 1 |
| b-dev2-run1-gpt6luna.json | 119 | 108 (91%) | 5 (4%) | store | 5.7 | 11.0 | 8216 | 539 | 0.130 | 1.09 | lookup 46, builder 45, reply 20, clarify 4, sql 3, overview 1 |
| b-dev2-run2-gpt6luna.json | 119 | 108 (91%) | 5 (4%) | store | 5.5 | 10.2 | 8026 | 537 | 0.127 | 1.07 | lookup 48, builder 45, reply 21, clarify 3, sql 2 |
| dev2-gpt6luna-base-a.json | 119 | 86 (72%) | 20 (17%) | file | 3.3 | 7.5 | 7492 | 418 | 0.114 | 0.96 | builder 86, reply 17, sql 8, clarify 8 |
| dev2-gpt6luna-base-b.json | 119 | 85 (71%) | 20 (17%) | file | 3.4 | 9.5 | 7677 | 418 | 0.116 | 0.98 | builder 83, reply 18, sql 10, clarify 8 |
| dev2-gpt6luna-lookup.json | 119 | 50 (42%) | 2 (2%) | file | 4.2 | 7.5 | 7877 | 302 | 0.112 | 0.94 | lookup 46, builder 39, reply 16, clarify 12, sql 6 |
| final-dev2-gpt6luna.json | 119 | 100 (84%) | 8 (7%) | file | 5.6 | 13.3 | 7403 | 520 | 0.119 | 1.00 | lookup 48, builder 35, reply 20, sql 11, clarify 5 |
| final-extra-gpt6luna.json | 40 | 32 (80%) | 2 (5%) | file | 4.1 | 13.5 | 7187 | 459 | 0.038 | 0.95 | reply 12, overview 11, clarify 9, builder 6, sql 2 |
| final-gpt6luna-dev.json | 250 | 223 (89%) | 19 (8%) | file | 2.9 | 5.9 | 6009 | 246 | 0.181 | 0.72 | builder 185, reply 31, sql 19, clarify 15 |
| final-heldout-gpt6luna.json | 120 | 96 (80%) | 12 (10%) | file | 5.6 | 12.3 | 7506 | 586 | 0.125 | 1.04 | lookup 50, builder 34, reply 21, sql 7, clarify 7, overview 1 |
| gateA-dev2-gpt6luna.json | 119 | 97 (82%) | 7 (6%) | file | 4.2 | 9.9 | 6713 | 399 | 0.104 | 0.87 | lookup 49, builder 38, reply 15, clarify 11, sql 6 |
| gateA-heldout-gpt6luna.json | 120 | 89 (74%) | 14 (12%) | file | 4.0 | 9.2 | 6722 | 412 | 0.105 | 0.88 | lookup 48, builder 33, clarify 16, reply 16, sql 7 |
| harness-gpt6luna-dev-run1.json | 250 | 223 (89%) | 15 (6%) | file | 2.8 | 5.6 | 5800 | 236 | 0.175 | 0.70 | builder 189, reply 30, sql 17, clarify 14 |
| harness-gpt6luna-dev-run2.json | 250 | 224 (90%) | 19 (8%) | file | 2.7 | 5.4 | 5786 | 232 | 0.174 | 0.69 | builder 186, reply 29, sql 19, clarify 15, legacy 1 |
| heldout-gpt6luna-askrule.json | 120 | 83 (69%) | 20 (17%) | file | 3.1 | 8.6 | 7513 | 459 | 0.118 | 0.98 | builder 76, clarify 21, reply 15, sql 8 |
| heldout-gpt6luna-before.json | 120 | 72 (60%) | 0 (0%) | file | 3.4 | 8.7 | 6630 | 471 | 0.108 | 0.90 | - 120 |
| heldout-gpt6luna-final.json | 120 | 81 (68%) | 18 (15%) | file | 3.1 | 6.7 | 7505 | 380 | 0.113 | 0.94 | builder 75, clarify 21, reply 16, sql 8 |
| heldout-gpt6luna-harness.json | 120 | 81 (68%) | 21 (18%) | file | 2.8 | 7.3 | 7497 | 370 | 0.112 | 0.93 | builder 76, clarify 21, reply 17, sql 6 |
| para-gpt6luna-harness.json | 65 | 21 (32%) | 9 (14%) | file | 3.4 | 7.3 | 6418 | 302 | 0.052 | 0.79 | builder 54, sql 4, reply 4, clarify 3 |
| steps123-dev2-gpt6luna.json | 119 | 103 (87%) | 9 (8%) | file | 5.6 | 11.1 | 7593 | 532 | 0.122 | 1.03 | lookup 48, builder 32, reply 21, sql 12, clarify 5, overview 1 |
| steps123-dev2-run2-gpt6luna.json | 119 | 104 (87%) | 10 (8%) | store | 5.5 | 11.1 | 7530 | 502 | 0.119 | 1.00 | lookup 48, builder 33, reply 20, sql 12, clarify 4, overview 2 |
| steps123-extra-gpt6luna.json | 40 | 33 (82%) | 2 (5%) | file | 4.9 | 8.1 | 6945 | 411 | 0.036 | 0.90 | overview 13, reply 11, clarify 8, builder 7, lookup 1 |
| steps123-heldout-gpt6luna.json | 120 | 99 (82%) | 11 (9%) | file | 5.3 | 10.8 | 7780 | 490 | 0.123 | 1.02 | lookup 50, builder 27, reply 20, sql 11, clarify 8, overview 4 |
| v1-builder-gpt4omini.json | 250 | 92 (37%) | 0 (0%) | file | 5.3 | 14.7 | 3378 | 319 | 0.175 | 0.70 | - 250 |
| v1-subset-gpt54-graded.json | 81 | 32 (40%) | 0 (0%) | file | 5.3 | 13.0 | 3565 | 297 | 0.058 | 0.71 | - 81 |

### Experiments that were dropped, and why

| Experiment | Result | Decision |
|---|---|---|
| Rule "a message that names nothing continues the previous turn" (first version) | fired on 4 right questions back for 1 wrong | dropped, later back as a product rule with the reading shown |
| Cue patterns for "my rows" | kept 27 of 35 filters, added 6 unasked | replaced by the small question (34 kept, 1 lost, 0 added) |
| Asking the action step to quote its evidence for "me" | kept 25, added 2; lost filters the user asked for | replaced by the small question |
| Small question as a function tool | 33 kept / 2 lost / 1 added | JSON-schema form kept (34 / 1 / 0) |
| Reasoning low gate run with one embedding failure | search by meaning off for 300 s, half the lookups lost | run discarded (0.22 USD), back-off now 10 s |
| `other_reading` field on the action step | filled on 0 of 5 open messages, 1 of 69 clear; call cost doubled | removed |
| Code check "follow-up dropped the earlier scope" | fired on 1 of 119 and 3 of 250, missed its two targets | not built |
| "Model gives only the change, code merges the spec" for follow-ups | 3 of 33 wrong fields are lost filters, 17 are invented | not built; check invented filters instead |
| C: code check "keep a filter only when the message or the previous spec states it" (dry run on saved specs, no API, 2026-12-07) | dev (3 older runs, 361 filters): flags 8 of 46 filters the gold spec does not have and 32 of 264 it does; specs it changes: 1 fixed, 21 broken. dev2 (6 runs of the current code, 367 filters): only 3 such filters exist, none flagged; 30 of 308 asked filters flagged; 0 fixed, 18 broken | not built. The filters nobody asked for are either the same rows in other words ("until now" as date_to today, "still" as open) or carried over from the previous turn when the topic changed, and those have a source; the false flags are names said by meaning ("decor", "speaker budget", "ban ay") |
| Line asking the action step for a query with the bare shared name, so code answers for each person (2026-12-07) | the model kept its question on all 7 messages with a shared name and no item, for one more model call each | removed; the question back stands |
| gpt-5.4-nano for the planner | leaves real costs at 0 less often than before but overestimates minimum budgets | kept off the planner |

## What's next

Ordered by urgency. gpt-4o-mini shuts down on 2027-01-14.

1. **Chat on a new event: 84.5% right on dev2 + held-out, 8% wrong stated as fact; targets 85% and under 6%.** Analysis of the gate of steps 1 to 3 (saved runs only, 2026-12-07):
   - **The gate cannot see a 3-point move.** The same held-out baseline answers were graded twice: 96 right in the earlier round, 102 in this one (8 of 120 grades differ; dev2 4 of 119). Only 57 of 239 answers have the same text in two runs, so almost everything is regraded each time. "Held-out 85% -> 82%" and "dev2 82% -> 87%" are both inside grader plus run noise.
   - **The new mechanisms are neutral to good; the losses come from the action step choosing another path.** Same path in both runs: 9 won, 4 lost. Path changed (21 of 239 messages): 5 won, 8 lost. Five messages moved from the builder to text-to-SQL, four of them chosen as `sql` outright.
   - **The mechanisms fire rarely:** "me" filter added 2 times, small count named 1, other items named 8 (right 6 before, 5 after), scoped overview 4. Low leverage on these sets.
   - **The unseen event fails elsewhere than dev2.** Held-out: 19 of its 21 not-right answers are clear messages; follow-ups 22 of 31; not right by path: builder 6 (5 lists), text-to-SQL 7 of 11; ambiguous messages are 8 of 10 right. dev2: 7 of 16 not right are ambiguous. Step 2 was aimed at a dev2 problem.
   - **Text-to-SQL:** 23 messages in both sets, 12 right, and 9 of the 20 wrong-stated-as-fact answers.
   - **Plan, in order (cap 0.8 USD):**
     - **A. Done** (see "Part A"): grade store, two graders, two runs, action stability. Still to do before the next step: a second run of the baseline it will be compared with.
     - **A2. Done** (see "A2 and the SQL writer"): no builder / text-to-SQL swaps left; dev2 102, 104 -> 109, 107; text-to-SQL 8 of 12 -> 13 of 13 and 13 of 14. Left of it: 5 messages that are asked back in one run and answered in the next.
     - **B. Done** (see "B: the spec says more"): text-to-SQL went from 11 to 12% of dev2 messages to 2 to 3%; accuracy unchanged (108, 108 against 109, 107); three late fixes are unit-tested only.
     - **C. Dropped** after a dry run (see "Experiments that were dropped"): a source check on filters breaks far more specs than it fixes, and on dev2 the current code writes almost no filter the gold spec lacks (3 of 311).
     - **Held-out scored** (see "Held-out event with A2 and B"): 97 and 99 of 120 (81%, 82%), wrong stated as fact 8 to 9%. The targets (85%, under 6%) are not met; lists (16 of 26) are the largest group of misses.
     - **E. Later:** unclear messages on the query path (dev2 5 of 12): run the earlier scope and the whole event and answer both when they differ. "Not stored" against a question back for money coming in.
   - **Known costs:** median reply 5.3 to 5.6 s (builder path 8 to 9 s, lookup 5.4 s, reply 2.6 s).
2. **Backend, in parallel with the chat work** (no API cost):
   - done 2026-12-08 (see "Security of the chat and dependency upgrade"): roles by project, chat history by project and user, SQL limited to the project by rewriting, read-only session;
   - run the app once against a MySQL server and read `db_session` in `/healthcheck` (the read-only session and the time limit are unit-tested only); the `.env` database is not reachable from outside, so use a local MySQL in Docker;
   - done 2026-12-08 (see "Sign-in design and the remaining findings"): HTML of answers cleaned at the exit, planner state under the token's user, operator routes need scope `admin`, token claims `aud` / `iat` / lifetime, secret rotation;
   - about 15 database round trips per chat message with no cache;
   - auth: put `PLANZ_API_KEYS` and `PLANZ_AUTH_MODE` in the server's `.env` (compose now stops without the mode), send the backend team "Calling the API" from the README and their key, read `auth.since_start` in `/healthcheck`, then `enforce`;
   - build the image once from the lock file and set real prices in `PLANZ_LLM_PRICES`;
   - the model calls of `/description`, `/dependency` and `/budget_category` run outside any trace span, so their tokens are not counted.
3. **Budget:** gpt-5.4-nano still leaves real costs at 0 (Tet party: its pricing round priced none of the 14 tasks at 0) and overestimates minimum budgets. Luna, the default, does neither; keep nano off the planner unless this is fixed.
4. **Writing quality:** finish `tests/plan_quality` (judge vs hand scores) and commit it.
5. **Eval upkeep:**
   - audit the 17 doubtful references in the realistic set;
   - measure Luna prompt caching;
   - extend the chat database cases.
6. **Housekeeping:**
   - done 2026-12-08: the version mismatch and `LLMChain` are gone with the dependency upgrade, and the local dev venv holds exactly the new lock;
   - `langchain-community` is no longer maintained upstream (it warns on import): move `SQLDatabase` and `FAISS` off it;
   - possibly add GitLab CI.
