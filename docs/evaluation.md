# Tests and evaluation

Part of the PlanZ backend docs; start from the [README](../README.md).

## Tests

`tests/failure_set.json` collects inputs that broke or misled earlier versions: Vietnamese amounts, effort strings, solar and lunar dates (no year, leap month, day 30 in a 29-day month, ambiguous `15/1`), relative deadlines, command-bar updates and questions, edits, budget checks, mourning topics, and multi-turn intake. `tests/test_sql_agent.py` runs the chat agent against a small SQLite database. `tests/fake_planz.py` is a fake PlanZ database that runs the agent's MySQL through sqlglot; every few-shot example must pass the guard and run on it. `tests/sql_gold.json` holds 42 questions (22 basic, 20 hard), each in English and Vietnamese, with the rows a correct answer needs and the fixed query that should answer it (or none); offline, the reference queries and fixed queries are checked against them, and `PLANZ_LIVE_EVAL=1 pytest -m live tests/test_sql_gold.py` scores the real agent (`PLANZ_GOLD_LANG=en` or `vi` for one language). Add a case for every new bug.

GitHub Actions (`.github/workflows/tests.yml`) runs the deterministic tests on every push and pull request, installing `requirements-lock.txt` (exact versions; the loose `requirements.txt` makes pip backtrack for many minutes). After changing a dependency, build a clean venv from `requirements.txt`, run the tests in it, and write `pip freeze` into `requirements-lock.txt` under its comment lines; `pip check` must pass. `requirements.txt` carries the lowest versions that hold the security fixes GitHub reported (December 2026).

```bash
pytest tests                                    # deterministic cases, no API key, about 30 seconds
PLANZ_LIVE_EVAL=1 pytest -m live tests          # live cases against the real agents (OPENAI_API_KEY or a local model)
```

The live cases check invariants (three tables, totals that match their rows, the user's budget kept, one row fewer after a delete, details kept across turns), not exact wording. `PLANZ_EVAL_MODEL` picks the model (default `gpt-4o-mini`).

### Realistic chat eval

`evals/` scores `/chat` end to end on 250 chat messages in 78 sessions, written by ChatGPT to sound like real users (Vietnamese with and without accents, English, mixed; follow-ups, ambiguous questions, out-of-scope requests, small talk) over one wedding project (`data/dataset.json`, loaded into a fake PlanZ database with a decoy project). `data/refs.json` holds the reference rows for every answerable message, drafted by gpt-5.4 and checked by hand; do not regenerate it (it cost about $5). `data/audit_items.json` lists 17 references still in doubt.

```bash
venv/bin/python evals/e2e_real.py run evals/data/refs.json out.json   # paid API, see the script
venv/bin/python evals/rows_ok.py out.json            # rows that match the reference count as right
python3 evals/grade_dump.py out.json 0 40            # the rest, printed compactly for grading
python3 evals/grade_summary.py out.json grades.json  # totals by kind, language and query path
```

Results (Dec 2026, in `results/`): old flow 20%, query builder 37% (both graded by gpt-5.4), action flow 52% on gpt-4o-mini and 79% on gpt-6-luna, then 82% on gpt-6-luna after the "me" guard, milestone dates and the deleted-column rule (`action-gpt6luna-v3.json`; graded by Claude, which agreed with gpt-5.4 on 89% of a calibration subset; answers whose rows did not change kept their earlier grade). With grounding and the checks in code: 89% on these 250 messages (223 and 224 in two runs; `harness-gpt6luna-dev-run1.json`, `-run2.json`) and 68% on the held-out event below, up from 60% for the code before (`heldout-gpt6luna-before.json`, `heldout-gpt6luna-harness.json`). With the ask-or-answer rule on top: 218 and 221 on the dev set and 69% on the held-out event (`askrule-gpt6luna-dev-run1.json`, `-run2.json`, `heldout-gpt6luna-askrule.json`), the same within noise. Two runs of the same code differ on about 6% of messages, so a version is judged on two runs. With code asking back on shared first names and the "me" check on model-written SQL, it stayed at 82% (`action-gpt6luna-v4.json`): questions with two people of one name went from 58% to 68%, and the rest moved within run-to-run noise.

#### Legacy grading that can be repeated

Two runs of the same code are right on 102 and 104 of 119 messages, but 8 messages (7%) are right in one run and not in the other, and the action step gives another action for 8% of messages from the same prompt. Two graders agree on 93% of answers. So a gate keeps grades by (message id, answer text), gives every answer two graders and a third when they disagree, and runs a version more than once:

```bash
venv/bin/python evals/rows_ok.py run.json                         # rows that match count as right (builder and SQL paths)
venv/bin/python evals/grade_store.py todo /tmp/g 4 run.json ...   # sheets and grader prompts for answers still missing a grade
venv/bin/python evals/grade_store.py merge /tmp/g 4               # add the graders' files to results/grades/store.json
venv/bin/python evals/grade_store.py report evals/behaviour_labels.json base.json run1.json run2.json
STAGE_SAMPLE=2 venv/bin/python evals/stage_eval.py route r2.json  # the action step again, cached apart
venv/bin/python evals/stage_eval.py stability r1.json r2.json r3.json
```

Run-to-run spread is a diagnostic, not a universal significance threshold; comparisons need a fixed protocol and uncertainty appropriate to conversation/event clusters. `E2E_SHARD=k/n` splits a run by session over n processes (`e2e_real.py join` puts the parts together), and `evals/run_table.py` prints accuracy, speed, tokens and cost of every saved run (the tables in [results.md](results.md)).

#### Final-answer evaluation v2

`answer_eval.py` is the preferred tool for new final-answer audits. The commands above
and `grade_store.py` retain the **legacy** rubric so old numbers remain reproducible.
Legacy row matching is not a certificate that the final answer is correct, and its
language-insensitive grades must not be mixed with v2 grades.

V2 is offline: it reads saved run JSON, creates blinded review sheets, merges independent
reviews and reports metrics. It does not import the application, connect to MySQL,
load credentials, call a model or generate new chatbot answers. Implementation status
(2026-12-09): tests pass ([progress.md](progress.md), "Final-answer evaluation v2"); run with event data in every sheet, results there.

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
venv/bin/python evals/answer_eval.py prepare work/answer-v2-dev2 \
  --dataset dev2 --today 2026-12-03 \
  --run evals/results/qs-dev2-gpt6luna.json \
  --run evals/results/qa-dev2-gpt6luna.json
venv/bin/python evals/answer_eval.py sheets work/answer-v2-dev2/packet.json \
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
venv/bin/python evals/answer_eval.py merge work/answer-v2-dev2/packet.json \
  work/answer-v2-dev2/a-001.json --reviewer reviewer-a --store work/answer-v2-store.json
venv/bin/python evals/answer_eval.py merge work/answer-v2-dev2/packet.json \
  work/answer-v2-dev2/b-001.json --reviewer reviewer-b --store work/answer-v2-store.json
venv/bin/python evals/answer_eval.py report work/answer-v2-dev2/packet.json \
  work/answer-v2-dev2/private_map.json --store work/answer-v2-store.json \
  --out work/answer-v2-dev2/report-first.json
```

Repeat merge for every completed sheet. A repeated identical vote is a no-op; changing
an existing reviewer's vote is rejected. Reports need a new output filename, never an
overwrite. After both passes, create third-review sheets only if disagreements remain:

```bash
venv/bin/python evals/answer_eval.py sheets work/answer-v2-dev2/packet.json \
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
venv/bin/python evals/e2e_real.py para evals/data/refs.json evals/heldout/paraphrases.jsonl para.json
venv/bin/python evals/e2e_real.py robust out.json para.json   # same grade on a message and its rewording?
```

`heldout/paraphrases.jsonl` rewords 30 dev messages (same meaning, other words). An answer that is right only for the original wording is fitted to the words.

#### One stage at a time

`evals/stage_eval.py` scores a stage alone, so a change is measured where it acts and not through a full paid run. It needs `behaviour_labels.json` (what each message asks for) and `gold_specs.json` (for 129 list, count and ranking questions of dev and dev2: the query spec that returns the reference rows, or the reason no spec can).

```bash
REAL_DATA=dev2 venv/bin/python evals/stage_eval.py build              # gold spec in, reference rows out (no API)
REAL_DATA=dev2 venv/bin/python evals/stage_eval.py find               # is the task behind the answer found? (embeddings cached)
REAL_DATA=dev2 venv/bin/python evals/stage_eval.py find out.json      # the same with the action step's wording from a route run
REAL_DATA=dev2 venv/bin/python evals/stage_eval.py route out.json     # the action step alone (about 0.07 USD; cached by prompt)
venv/bin/python evals/stage_eval.py compare before.json after.json    # two route runs, message by message
```

`route` replays the earlier turns of each session from a logged full run, so two versions are scored on the same conversations, and it caches the model's answers by prompt: a rerun with the same prompt costs nothing. `compare` prints what was gained and lost with a sign test, so a difference of a few messages is not read as a gain. `tests/test_gold_specs.py` runs the `build` stage in the offline suite.

#### Held-out set

`evals/heldout/` is a second event the chat code and prompts were not tuned on until 2026-12-07, when its failures were read and fixed (it is a tuning set since; see [progress.md](progress.md)): a company year-end party (`data/dataset2.json`: 250 tasks, 18 people with two shared first names, deleted tasks, descriptions that hold facts) and 120 messages in 38 sessions by 7 personas (`heldout_messages.jsonl`). A number for an event the chat has never seen now needs a new event made the same way; keep that one for measuring, not for finding things to fix.

- Every message has `accept`: the reply types that count as right (`answer`, `answer_with_assumption`, `ask`, `not_stored`, `decline_write`, `chat`).
- Two keys, written apart: `answer_key.jsonl` from the message alone (no hints), and `refs.json` from reference SQL (`ref_sql.jsonl`) written from `wants` and run on the database. `compare_keys.py` lists where they differ. It flags 32 of 120; read by hand, these are extra detail in one key (a total row, a second related task) or a second fair reading, and no number was in conflict. Where the keys read a message differently (mostly "my tasks": assignee only, or also tasks the person helps on) the second reading is `alt_sql`, and `accept` was widened on 7 messages.
- All of it was written in ChatGPT (prompts in `heldout/prompts/`, steps 1 to 7), so it cost no API calls. `check_messages.py` validates a message file.

```bash
REAL_DATA=heldout venv/bin/python evals/gen_refs.py from-sql evals/heldout/refs.json \
    evals/heldout/ref_sql.jsonl evals/heldout/heldout_messages.jsonl   # rebuild refs, no API
REAL_DATA=heldout venv/bin/python evals/e2e_real.py run evals/heldout/refs.json out.json
```

#### Second dev set

`evals/dev2/` is a third event, used for tuning: a two-day tech conference in Da Nang 16 days before it opens (`data/dataset3.json`: 257 tasks, 22 people with two shared first names, 72 expenses) and 119 messages in 35 sessions by 7 personas (`dev2_messages.jsonl`). The first dev event is small (55 tasks, 9 people), so a rule that only works on a small event could not be seen there; this set is the size of the held-out event and may be read freely, which keeps the held-out set for measuring.

- Data and messages were written in ChatGPT with the prompts in `dev2/prompts/` (the held-out prompts with another event and other persona cards). The reference SQL (`ref_sql.jsonl`) was written from `wants` by Claude and run on the database until each query returned what `wants` says; there is no blind answer key here.

```bash
REAL_DATA=dev2 venv/bin/python evals/gen_refs.py from-sql evals/dev2/refs.json \
    evals/dev2/ref_sql.jsonl evals/dev2/dev2_messages.jsonl   # rebuild refs, no API
REAL_DATA=dev2 venv/bin/python evals/e2e_real.py run evals/dev2/refs.json out.json
```

#### A set kept for measuring

`evals/unseen/` is a fourth event that nobody tunes on: a charity road race (`data/dataset4.json`) and 360 messages, 30 from each of 12 personas. The held-out event stopped being a clean ruler once its failures were read, and 120 messages move by 6 to 8 between two gradings, so this set is three times larger and is written by question type, not freely: every persona has a fixed number of messages per intent of `behaviour_labels.json` (list 5, field 4, note 4, count or sum 3, yes or no 2, ranking 2, comparison 2, overview 2, not stored 2, write request 2, small talk 2), at least 4 refinements and 5 same-topic follow-ups, and exactly 4 messages that cannot be answered without asking back.

- It is made in ChatGPT with the prompts in `unseen/prompts/` (steps 1 to 4, 6 and 7; each file starts with how to use it). The reference SQL is written there too, from `wants` and the schema, so the session that develops the chat never reads the messages.
- Each line carries `intent`, `turn_role` and `ambiguity`; `kind` follows from them. `heldout/check_messages.py` checks ids (`u<persona><session>-t<turn>`), labels and the quotas per persona.
- Rule of use: run it, read the totals and the totals per question type, and stop there. A failure that is opened to find something to fix turns this set into a tuning set like the last one.

```
venv/bin/python evals/heldout/check_messages.py evals/unseen/data/dataset4.json evals/unseen/chat_P01.jsonl
REAL_DATA=unseen venv/bin/python evals/e2e_real.py run evals/unseen/refs.json out.json
```

The set as built on 2026-12-08: 24 people (one first name shared by three, one by two), 7 milestones, 13 budget categories, 260 tasks (9 deleted), 75 expenses; 360 messages with the quotas above met exactly and no problem from the checker; 262 messages have a reference query (17 of them are overviews with no query by design), the other 98 expect a question back or a reply without data. The reference queries and a blind answer key written without `wants` agree by code on 226 of 360; the 134 others were sorted and none showed a wrong reference ([progress.md](progress.md) has the breakdown and what was only sampled).

Baseline, `main` on gpt-6-luna, one run on 2026-12-08: 288 of 360 right (80%, 83% when reweighted to the held-out mix of question types), 31 wrong stated as fact (9%), 0.37 USD. Run steps for a later version: `e2e_real.py run` (with `E2E_SHARD=k/n` and `E2E_MAX_USD`), `e2e_real.py join`, `rows_ok.py`, then `grade_store.py todo`, `merge` and `report` with graders that work from `unseen/answer_key.jsonl` and report counts. [progress.md](progress.md) has the table per question type.

#### Question types

`evals/behaviour_labels.json` labels every message of the three sets with what the user wants: intent (a stored field of one item, a fact in a task's notes, a list, a number, a ranking, a comparison, a request to change data, something the app does not store, small talk), whose rows, time, the role of the turn and whether the message is unclear. The codebook is in the file. The labels give the share of each kind of question and its score (table in [results.md](results.md)), and they are the answer key for scoring the action step alone. Held-out labels are for counting only.

#### Lookup by meaning

Word match misses a task whose words differ from the question's (another language, a synonym, a fact kept in the notes under an unrelated title). `semantic.py` keeps one embedding per task (title and notes), cached in memory per project and refreshed only for rows whose text changed, and adds the three nearest tasks to what the action step sees. It uses the embedding model of `modules/services/llm.py`. A failure is logged and the chat goes on with word match alone; `PLANZ_CHAT_SEMANTIC=0` turns the lookup off (the tests do).

#### Find then read

A question about one item (one of its fields, a fact in its notes, a yes/no about it) is the `lookup` action: the model names the thing in a few words (`find`) and writes no spec. Code then searches (`grounding.search_items`): clear word matches first, then the items the previous answer showed, then the rows nearest in meaning, for tasks, expenses, milestones and budget categories, under the user's words and the model's naming of the thing. `query_builder.item_details` reads the full rows of up to 12 candidates and a short answer step (`LOOKUP_ANSWER_PROMPT`) answers from the one that holds the answer, names it, and says "not recorded" when none does. The items it used are returned as `rows` and kept for the next turn; the trace has `path: lookup` with the candidates, the items used and `found`. When the search finds nothing or the answer step fails, text-to-SQL takes the question and the reason is logged. Lists, counts and rankings stay with the query spec.

#### Whose rows

"Check ho c" asks a favour; "viec cua c" asks for the user's own tasks. The action step sets a "me" filter for both, so every "me" filter in a spec is settled by one small question of its own (`chat_action.WHOSE_PROMPT`: own / continues the previous question / not own), asked with the user's previous message and nothing else to decide. The filter stays for "own", and for a follow-up of a turn that was about the user's rows; otherwise code removes it. It is asked at most once per turn, only when a spec or the SQL keeps the asker's rows, and a failed call keeps the model's filter and logs why. The same answer says which part the user plays on those tasks (`part`: any, assignee, collaborator, not_assignee) and that replaces the spec's `person_part`: with reasoning the action step wrote "assignee" for a plain "what am I on" and lost the tasks the user helps on. A task spec with no person, from a message with a first-person word, is asked about too, and the filter is added when the answer is "own" (the word only triggers the question). The trace says what happened (`self`: own, continued, dropped, unchecked or added). A plain count of 1 to 10 tasks or expenses is answered with the rows themselves (`query_builder.SMALL_COUNT`), so "any overdue task nobody took?" names the two tasks. Asking the action step for its evidence inside the same answer, or asking it a second time to "quote the words or remove the filter", lost filters the user had asked for (numbers in [progress.md](progress.md)).

One person's tasks in both parts ("task cua e", "viec cua Khoa") come back with a `part` column (leads / helps), the led ones first, and the counts of each (`query_builder.LEAD_HELP`); the answer gives the two apart, so "13 tasks are yours" no longer stands for 3 led and 10 helped. An overview of one person is the work they lead. A team ("HR", "media team") is every role whose title covers it (`role: "A | B"`), not title words and not a question back. Two rules keep an empty result from being said as a fact: a deadline window from today on, on overdue or late tasks, is dropped (`chat_action.impossible_period`, trace `period_dropped`); and when a spec finds nothing with filters copied unchanged from the previous turn (milestone, category, role, priority, title words, dates), it runs again without them, answers the wider set, says the reading it took and that the narrow one has none (trace `carried_dropped`).

#### What the chat stores, what it cannot do, and the overview

`capabilities.py` holds as data what the app stores for an event, what it does not (phone numbers, guest lists, invoices, weather) and what the chat cannot do (it is read only). The action step reads that table in its prompt and only decides the kind of reply (`reply_kind`: not_stored, decline_write or chat); for the first two, code sends the fixed sentence from `capabilities.reply`, so the reply is the same on every run and never holds a guessed fact. "How is the event going", "what needs attention" and "what should I do first" are the `overview` action: `overview.event_overview` computes the figures with a fixed set of queries, `attention_points` orders what is late, overspent or coming up, and one call writes the answer or the advice from those figures only. If that call fails the points are sent as a plain list; if no figure can be read, text-to-SQL answers. Text-to-SQL is chosen by code as well as by the model: a spec that says what it cannot express (`unsupported`) is sent there whatever the action label (`chat_action.needs_sql`), and the SQL writer gets a context block (the user's words, the previous question and filters, this turn's filters, who is asking, user ids) and the data rules generated from the builder's own constants (`query_builder.DATA_RULES`). Few messages need it: the spec can name a second person on the same task (`also_person`) and a title to leave out (`not_text`), and a question that sets two figures against each other (two periods, spending against a budget, done out of all, the days between two deadlines) is two specs (`ChatAction.spec2`): code runs both and computes the difference, the percentages, the sum and the days (`query_builder.figure`, `combine`), and the answer copies them. When a side has no single figure, text-to-SQL answers with both sets of filters. The same question about a part of the event ("what should I do first this week", "anything at risk before the rehearsal") is `overview` with a spec for that part: the builder lists its open tasks, `overview.scoped_overview` computes the same figures from them, and the answer says which part it covers (`trace.overview_scope`); a part the builder cannot place falls back to the whole event. Code writes the first line of every overview (`overview.status_line`): for the event, days to its deadline, tasks done of all, open and overdue, budget spent; for a part, its tasks done of all (`part_figures` counts them by status), its budget when it is a category and its due date when it is a milestone. "Who should I chase" and "is anyone carrying too much" get a ranking of people computed by code and written under that line (`ranking_point`, `ranking_line`); a period that starts today or earlier ("from now to the weekend") counts open tasks due by its end, overdue ones included (`chat_action.overview_scope`); and "are we on track / will we make it" ends with one fixed line saying the figures show status, not a forecast (`verdict_note`, `trace.overview.verdict`). A lookup whose words fit several items ("the task due yesterday" when two were due) answers from the most likely one and names the others in a last line written by code (`LookupAnswer.others`, `checks.other_items_line`).
