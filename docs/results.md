# Results for reports

Every number measured since v1, for the text-to-SQL report. How each was produced is in [progress.md](progress.md) and [evaluation.md](evaluation.md).


Everything measured since v1 in one place. The sections above say what each change was; `evals/run_table.py` prints the per-run table again from the files in `evals/results/`.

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
4. **Writing quality:** finish `evals/plan_quality` (judge vs hand scores) and commit it.
5. **Eval upkeep:**
   - audit the 17 doubtful references in the realistic set;
   - measure Luna prompt caching;
   - extend the chat database cases.
6. **Housekeeping:**
   - done 2026-12-08: the version mismatch and `LLMChain` are gone with the dependency upgrade, and the local dev venv holds exactly the new lock;
   - `langchain-community` is no longer maintained upstream (it warns on import): move `SQLDatabase` and `FAISS` off it;
   - possibly add GitLab CI.
