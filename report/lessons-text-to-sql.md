<!--
Draft for Medium and the author's site. Before publishing:
- Vitex Software agrees to publication (all data here is synthetic, but the product and code are theirs).
Figures: report/figures/*.svg (GitHub), report/figures/png/*.png (Medium).
Rebuild: python3 report/figures/build_report_figures.py (needs Chrome for the PNGs)
-->

# Building a reliable database chat around a small language model

*What I learned about query design, ambiguous questions and measuring correctness, from an event-planning assistant that answers in Vietnamese and English.*

An event manager should be able to ask which tasks are overdue, who owns them, or how much is left in the decor budget, without opening three screens and counting rows by hand. That was the idea behind the database chat of PlanZ, an event-planning product of Vitex Software used by teams in Vietnam. The chat reads one event's tasks, expenses, budget categories, milestones and members, and answers in Vietnamese or English. It never changes the data.

I worked on PlanZ's AI backend from 2023 to 2026. Its first chat ran in production. The version in this article is the second one, released as [PlanAsk](https://github.com/tmkhang1999/PlanAsk). I designed and built it: the query layer, the code that checks the model, the SQL safeguards, and the evaluation sets and protocol. The one part I did not do by hand is grading the final answers. With no annotation team, that work was done by LLM graders, two per answer.

The hard part was not SQL. Users type without accents and in shorthand: "check ds cv qua han chua xong" means "check the list of overdue tasks that are not done". They follow up with "ai bi nhieu nhat" (who has the most?). Two people on the same event are both called Linh, and amounts come as "1tr5", which means 1.5 million dong.

I set four requirements before I started:

- answer questions about one event from its database, and never write to it;
- understand informal Vietnamese, English and follow-up questions;
- cost about 0.001 USD in chat-model calls per message, so frequent use stays cheap;
- reach about 85% correct responses on an event that was never used for tuning, with under 6% wrong answers stated as fact.

That cost limit ruled out solving quality with a large model. Instead I built a system around a small one: code looks up names, dates and amounts in the event's data, fixed queries cover the common questions, a few rules decide when to ask back, and code checks what the model chooses before anything runs.

Here is where it ended up. On the first development set, the score went from 20% for the first version to 89%. On a separate test event whose messages I never read, the first run scored 80% (288 of 360 messages), with 9% wrong answers stated as fact. A later revision reached 83% on the same event, with wrong answers still at 9%. Neither target is reached yet. One message costs about 0.001 USD and takes a median of 5.6 seconds on gpt-6-luna (0.10 USD per million input tokens). V2 now runs in PlanZ with real users. These numbers come from synthetic events graded by LLMs, and real users ask in more ways than any test set covers, so they are a check, not a guarantee.

![Figure 1](figures/png/demo.png)

*Figure 1: Two conversations from a synthetic test event, redrawn from saved answers and translated from Vietnamese (the translations are mine; Figure 2 shows messages as typed). Left: two people are named Linh, so the chat asks which one, then lists two tasks. Right: shorthand without accents; the chat lists 26 overdue tasks (cut to two here), names the person with the most, and checks for late tasks without an owner.*

<details markdown="1">
<summary>Original Vietnamese chats (as tested)</summary>

![The two chats of Figure 1 in the original Vietnamese](figures/png/demo-vi.png)

</details>

The rest of the article explains how the system works, how it decides when to ask the user, how I measured progress, and which ideas failed. Measuring turned out to be harder than building the chat, and I think it is the most useful part for other teams.

---

## 1. Why ordinary text-to-SQL was not enough

Text-to-SQL means translating a question in plain language into a database query. In my case, three things made the questions hard, and none of them is about SQL syntax.

**The language.** Users mix Vietnamese with and without accents, English words and shorthand: "pic" for the person in charge, "cv" for tasks, "tre" for late. Amounts come as "15tr" (15 million dong), "800k" (800 thousand) or "15-20tr" (15 to 20 million).

**The conversation.** On the largest test event, 41% of the messages are follow-ups like "only the late ones" or "and for decor?". The right query depends on what the previous turn was about.

**Unclear questions.** "Linh's open tasks" is clear to the user, but the event has two people named Linh. "Remind everyone who is late" asks for something a read-only chat cannot do. Section 3 is about these.

![Figure 2](figures/png/messy-messages.png)

*Figure 2: Real messages from the development and held-out events, with what the hard words mean. None of them needs hard SQL; each is hard to read.*

I read the design of the main public benchmarks to see whether one of them would tell me how my chat would do. I did not run my system on them, because none of them matches this setting:

| Benchmark | Language | Turns | Unclear or unanswerable questions |
|---|---|---|---|
| [Spider 2.0](https://arxiv.org/abs/2411.07763) (2025) | English | one task, many steps | no |
| [CoSQL](https://aclanthology.org/D19-1204/) (2019) | English | dialogues | yes |
| [Vietnamese Spider](https://aclanthology.org/2020.findings-emnlp.364/) (2020) | Vietnamese, formal | one | no |
| [PRACTIQ](https://aclanthology.org/2025.naacl-long.13/) (2025) | English | 4-turn dialogues | 4 ambiguous and 4 unanswerable types |

*Table 1: Public text-to-SQL benchmarks I compared with the chat. The Vietnamese dataset is a careful human translation of Spider, so its questions read like textbook questions, not chat messages.*

There is a second difference. Most benchmarks score the SQL query. My users never see the SQL. They read a sentence and a list, so a correct query under a wrong sentence is a wrong answer for them (Figure 3). And sometimes the correct response has no SQL at all: "Which Linh do you mean?" So I built my own test events (Section 4), where every message is labelled with the kinds of reply that count as correct.

![Figure 3](figures/png/score-reply.png)

*Figure 3: Query and reply are scored apart. Top: the query returned the right rows, but the sentence under them was wrong. Bottom: a question back has no SQL to score, and the reply is what counts. The wording of both replies is illustrative.*


---

## 2. Designing around a small model

The first version gave the model the database schema and asked it to write SQL for every message. It answered 20% of the first development set correctly. The design I ended with follows one rule: **the model handles language and intent, and code handles as much of the name matching, query building, arithmetic and access control as it can.** The model still makes decisions, but each one is small, and code checks it.

![Figure 4](figures/png/pipeline.png)

*Figure 4: How one message is answered. Lilac steps are code, peach steps are model calls. Findings from the checks go back to the model, and model-written SQL gets up to three attempts. A last model call writes the reply from the rows.*

### 2.1 Fixed queries first

Most questions in an event app are the same few questions with different filters: what is late, who owns what, how much is left in a category. I wrote nine fixed queries by hand for them (Figure 5).

![Figure 5](figures/png/fixed-queries.png)

*Figure 5: The action step picks one of nine hand-written queries, writes its own SQL only when none fits, or answers without data. The share of model-written SQL fell from 11-12% to 2-3% on the second development event.*


The model does not write these queries. In one call, which I call the action step, it chooses what to do: run a fixed query, write its own SQL, ask a question back, or reply without data. For a fixed query, it fills a short structured description of the query, which I call a spec: the subject, a person, a status, a date range. Code then matches the names against the event's data, binds every value as a parameter and runs SQL written by hand (Figure 6).

![Figure 6](figures/png/fixed-query.png)

*Figure 6: One spec, copied from a real trace (accents removed from the name), becomes one parameterized query. The model fills the spec; the dashed area is code only.*

Model-written SQL is kept for questions the fixed queries cannot express. After several rounds it became rare: 2 to 3% of the messages on the second development event, down from 11 to 12%.

### 2.2 Grounding: look up the words first

Many wrong answers came from the model guessing what a word refers to. Is "decor" a task, a budget category or an expense? Does "hom 18" ("on the 18th") mean the 18th of this month?

So before the model sees a message, code looks up its words in the event's own data and adds what it finds to the prompt. This is what I call grounding (Figure 7).

![Figure 7](figures/png/grounding.png)

*Figure 7: Grounding on a real message. Code finds both people named Linh before the model reads it; the same step turns "hom 18" and "1tr5" into a date and an amount.*

Grounding also looks up titles of tasks, expenses, milestones and categories; a match on one common word is marked as weak. Words that differ from the stored titles, such as a synonym, another language or a fact kept only in a task's notes, are found by a second search over one embedding per task.

### 2.3 Follow-up questions

For a follow-up, the action step sees the new message, the last turns, the previous spec and the items the previous answer showed. Most follow-ups are the previous spec with one field changed: "only the late ones" after a list of open tasks keeps the person and changes the status from open to overdue; "and for decor?" swaps the category. The prompt asks the model to start from the previous spec and change only what the new message changes, and code checks the result (next section).

![Figure 8](figures/png/follow-up-spec.png)

*Figure 8: Two real follow-ups, each the previous spec with one field changed (peach). A field that only repeats the message's words is left out. The row counts are what each query returned.*

### 2.4 Checks after the decision

After the model chooses, code compares the choice with the message. Each finding is one line sent back to the model, which decides again, at most twice, and may keep its first choice. Figure 9 shows the loop for a message that names a time ("this week") while the spec has no date filter.

![Figure 9](figures/png/checks.png)

*Figure 9: The checks loop on one example. The check finds a time word and no date filter; the model decides again, at most twice, and may keep its choice.*

Other findings:

- the question is about money, but the chosen query reads the task list;
- a clearly named item is missing from the result;
- a word with a fixed meaning is ignored: "chua assign" (not assigned) must set the "no owner" filter.

Each check is a rule for a kind of message, not a patch for one message. I kept a check only if, on the development sets, it fired on the messages it was meant for and almost nowhere else.

### 2.5 Safeguards for model-written SQL

Before model-written SQL reaches the database, code parses it with [sqlglot](https://github.com/tobymao/sqlglot) and refuses anything but a single SELECT on allowed tables, with listed functions and a filter on this event's project. Code then rewrites every table into a view of this project only and runs the query in a read-only session with a time limit (Figure 10). If the database refuses it, the model gets the error and up to three attempts.

![Figure 10](figures/png/sql-guard.png)

*Figure 10: What code does with model-written SQL. Each refusal names the exact problem; it goes back to the model, as does any database error, and after three attempts the user gets a plain error.*

These are risk mitigations, built because a chat that writes SQL from user text is an injection surface. They are unit-tested, but they have not had an independent security test, so I do not claim more than that.

### 2.6 One message from start to finish

Here is a real trace from a test event (a company year-end party), in a session by an HR manager. Figure 1 (left) shows the conversation; the steps show what happens inside.

1. The user asks "Linh con nhung viec gi chua hoan thanh?" (which tasks does Linh still have open?; typed with accents, shown here without). Grounding finds two people called Linh (Figure 7), and nothing in the previous turn separates them, so the chat asks which one is meant.
2. The user answers "Linh ben nhan su cong ty nhe, chi lay nhung viec den han tu gio den het tuan sau thoi" (the Linh in company HR, and only tasks due from now to the end of next week). Grounding now matches "Linh ben nhan su" (Linh in HR) to one person by the role words.
3. The action step chooses a fixed query and fills this spec (copied from the trace; accents removed from the name):

   ```json
   {"subject": "tasks", "person": "Linh Tran Khanh", "person_part": "assignee",
    "status": "open", "date_from": "2026-12-03", "date_to": "2026-12-13"}
   ```

   The checks find nothing to send back, and code binds the spec into a parameterized query (Figure 6).
4. The reply opens with the reading it took ("I read this as: Linh = Linh Tran Khanh") and lists the two tasks, due on 7 and 11 December.

That turn took 5.9 seconds and about 8,100 input and 700 output tokens.

### 2.7 How the score moved

![Figure 11](figures/png/dev-history.png)

*Figure 11: Development history on the first development set (250 messages, one wedding event, tuned on throughout). The code, the model and the grader all changed along the way, so the steps are not clean estimates of what each change did.*

With the same model (gpt-4o-mini), fixed queries and the action step took the first set from 20% to 52%. Switching to gpt-6-luna took it to 79%, the largest single step. Grounding and the checks added the last part, to 89%. Both the model and the system around it mattered, and these runs cannot split the credit exactly.

This design handled questions with one reasonable reading well. It did not decide what to do when a question had more than one.

---

## 3. When to ask and when to answer

A chat that never asks back will give some confident wrong answers. A chat that asks too often is tiring. PRACTIQ ([Dong et al., 2025](https://aclanthology.org/2025.naacl-long.13/)) and CLARITY ([Sarwar et al., 2026](https://aclanthology.org/2026.acl-industry.86/)) both show that current LLM systems struggle here; in CLARITY, models often notice that a question is unclear but cannot say which column or value makes it so.

In my test events, unclear messages fell into three groups:

- **A shared name or a missing referent:** "Linh's tasks" with two Linhs; "how much is it?" with no earlier turn. The data shows the candidates.
- **An open scope:** "how much is left?" right after a turn about the decor category. It could mean decor or the whole event. This is close to the scope ambiguity in [AMBROSIA](https://arxiv.org/abs/2406.19073).
- **A vague message:** "sao r a" (how is it going?) or "any news?", which names no topic at all.

### 3.1 The rule

At first the model decided when to ask, and it asked too often: 16 times on 216 clear messages. A small amount of reasoning in the action step, together with a table of what the chat can and cannot do, brought that to 2 of 216, at a cost of about 1.5 seconds per message. Then I moved the rest of the decision into code.

![Figure 12](figures/png/ask-or-answer.png)

*Figure 12: The core ask-or-answer rule. Code picks the branch from the candidates that grounding found and from the previous turn; the model only writes the answer or the question.*

1. **One clear reading: answer, and say which reading was taken.** Code counts a reading as clear when the previous turn was about that name or amount, when a follow-up names nothing new and the previous turn had one subject, or when role words follow a shared name ("Linh ben nhan su", meaning the Linh in HR, or "Linh agency"). The reply opens with the reading, so the user sees a wrong guess at once and can correct it. This is what separates it from the rule that failed in Section 5, which continued the previous turn without saying so. A first message that names nothing has no previous turn and goes to the vague-message rule below.
2. **A few candidates with short answers: answer for each.** My limits are up to three people with one first name and up to ten rows in total. I chose these by judgment, not by a test.
3. **Otherwise: ask one focused question**, with the candidates as options the user can tap.

Answering for every candidate is a reasonable choice here because the chat only reads data. In a system that writes data or moves money, a wrong guess costs more, and I would ask more often.

### 3.2 Options instead of a typed answer

A question back costs the user one more message, and that message can be unclear again ("the other Mai") or name someone the event does not have. When the candidates are already known from the data, the chat now sends them as options that the page shows as buttons.

![Figure 13](figures/png/options.png)

*Figure 13: Options the user can tap instead of typing, from saved test runs, translated from Vietnamese. Left: a vague first message gets the parts of the event that have something to report. Right: a first name two people share gets one option per person, with their role.*

The options always come from code, never from the model: the people who share a name, the parts of the event with data, or items spelled close to a name the event does not have. A tap sends back the key of the option, and the server applies what that option meant when it was offered, so the model reads only the rows it writes the answer from. Typing still works (a typed number or the exact label counts as a pick), options stay open for the next turn only, and a page that does not draw buttons gets a numbered list.

In a scripted test on the second development event (16 short conversations), all 6 questions about a shared first name came with options. The script made 5 picks, and all 5 were answered with the right figure, checked against the database. That is a small check, and on the test event it adds little to the score, because shared names were already handled correctly. Its value is that it removes one common way for the user's second message to go wrong.

### 3.3 What it fixed and what it did not

On the test event, the chat handled all 16 messages with a shared name or a missing referent correctly. Vague messages and open scopes were weak: 2 of 10 and 1 of 11 correct (Figure 14). I found the causes without reading that event's messages: its counts per question type and per path pointed to the overview path, and the same kinds of failures on the development events, which I could read, showed what went wrong. These messages were answered as if they were clear, with a full overview or a count for the wrong scope, and the reply did not say which reading it took. This is also most of why overviews scored 29% on the test event (Figure 18).

![Figure 14](figures/png/unclear.png)

*Figure 14: Correct responses for the three kinds of unclear message on the test event, one square per message.*

The fix was again a rule for a kind of message. A first message that names no topic now gets a question back that lists the parts of the event with something to report, each with its figure, without a model call. A count or a total right after a turn about one part opens with the reading taken and offers the other scope as one option.

On a probe set of 60 messages written for these kinds, correct responses went from 62% to 78%: 13 messages became correct and 3 became incorrect (sign test, p = 0.021). I wrote that probe set after seeing the failures, so it is weaker evidence than a fresh event. On the test event the overall score went from 80% to 83% (26 messages became correct, 15 became incorrect, p = 0.12), and overviews from 7 to 16 of 24. The overall gain is not conclusive, partly because vague and open-scope messages are only 21 of the 360. I also count the 83% as weaker evidence than the first 80%: by then the test event's counts had already shaped my next round of work.

---

## 4. How I measured progress

Before the scores, here is what the chat was tested on. There are four synthetic events (Figure 15): a wedding, a conference, a year-end party and a road race, with 250, 119, 120 and 360 messages, 849 in total. Each has its own people, tasks, expenses and milestones. The messages fall into eleven question types, from small talk and requests for data the event does not store to counts, rankings and overviews, with 24 to 60 messages per type on the largest event (Figure 18). They look like the messages in Figure 2, not like textbook questions: "con bn cv tre ma chua co pic" ("how many late tasks have no owner?"), "10tr la coc hay thanh toan het r a" ("is the 10 million a deposit or the full payment?") and, after a list of tasks, "and for decor?".

### 4.1 What counts as correct

Every test message is labelled with the kinds of reply that count as correct: an answer, an answer under a stated assumption, a question back, "this is not stored", a refusal of a write request, or small talk. A response is **correct** when it is one of the accepted kinds and its content matches the event's data. I report three numbers:

- **correct responses**, the headline score;
- **wrong stated as fact**: an incorrect answer from the data paths, which the user has no reason to doubt. My limit is 6%;
- **correct or safe**: correct, or a question back or plain reply that does not mislead.

So a correct-response rate of 80% is not the same as answering 80% of data questions: some correct responses are well-placed questions back or refusals.

### 4.2 Four events, and why a held-out set does not stay held out

I built four synthetic events, each with its own people, tasks and messages. The messages were written with ChatGPT from persona cards (an HR manager, a finance lead, an agency coordinator and others), with quotas per question type, and every answerable message has a reference SQL query. When I read these sets, they covered most of the questions and phrasings I expect from PlanZ users, and they gave me a repeatable test without customer data. They do not show how the chat does with real users. That needs real logs, which may contain things that personas do not.

![Figure 15](figures/png/lifecycle.png)

*Figure 15: The four test events and how each was used. A set stops being a test set once its failures shape the code.*

The first development event was small (55 tasks, 9 people), and a rule that only works at that size looked fine there. The second development event is the size of a real one (257 tasks, 22 people), so I could read its failures freely.

The held-out event shows the main trap. I measured on it for a while without reading its messages, and it scored 81 to 82%. Then I read its failures and fixed them, and it went to 88 and 91% in two runs (Figure 16). That number is no longer an estimate for a new event. [Dwork et al. (2015)](https://papers.neurips.cc/paper_files/paper/2015/hash/bad5f33780c42f2588878a9d07405083-Abstract.html) explain why: each decision based on a holdout score leaks information from it, and naive reuse overfits. They also give a principled way to reuse a holdout; I took the simpler route of a new event.

![Figure 16](figures/png/held-out.png)

*Figure 16: The held-out event before and after I read its failures, and the fourth event on its first run. The middle bars are tuning scores. The interval is 95% and is likely too narrow.*


So the fourth event is three times larger (360 messages) and has a strict rule: run it, read the counts (in total, per question type and per path), and stop. No message or answer is read. Its first run scored 80% (95% interval 76 to 84%), close to what the held-out event gave before I read it. Wrong stated as fact was 31 messages (9%), above my 6% limit, and correct or safe was 290 (81%). That is the result I trust most. It is still one synthetic event with the same schema, so it is initial evidence that the design carries over to a new event, not to new domains. The 360 messages also come in conversations, so they are not fully independent, and the interval above is likely too narrow. Figure 17 sets the result against the two targets from the start.

![Figure 17](figures/png/target-result.png)

*Figure 17: First run on the fourth event (360 messages) against the two targets from the start of the article. Both were missed: 80% against 85% correct responses, and 9% against a limit of 6% wrong stated as fact.*


![Figure 18](figures/png/question-types.png)

*Figure 18: Correct responses per question type on the test event (first run, 360 messages). The dashed line is the overall rate, 80%. Overviews and counts are the weak types. "Write request (declined)" means the chat correctly refused to change data.*

The 80% includes small talk, requests for data the event does not store, and write requests, where the chat did well (70 of 72). On the eight types that ask about the event's data, it was 218 of 288 (76%). For someone deciding whether to rely on the chat instead of the app's screens, that is the more useful number.

### 4.3 The same system gets different scores

Before I trusted any change, I measured how much a score moves when nothing changes.

![Figure 19](figures/png/noise.png)

*Figure 19: Two sources of variation, each measured twice on about 120 messages: the same answers graded in two rounds (top) and the same code run twice (bottom). The lines join two observed scores; they are not intervals.*

Grading the same 120 answers twice gave 96 and then 102 correct. Running the same code twice gave 102 and 104 correct, and 8 messages were correct in one run and not in the other. Only about a quarter of the answers had the same wording in both runs (30 of 119).

So I stopped comparing single runs. Each version runs twice, and I compare it with the previous version message by message: a sign test on the messages that became correct or incorrect, checked on both runs. Several changes that looked like gains of 3 to 5 points did not survive this.

### 4.4 The reference can be wrong too

On the first development set, 17 reference answers are still marked as doubtful after a hand check. On the held-out event, two answer keys written independently (one from the message alone, one from the reference SQL) differed on 32 of 120 messages. Read by hand, these were extra detail in one key or a second fair reading, and no number was in conflict.

[Wretblad et al. (2024)](https://aclanthology.org/2024.acl-short.34/) found the same kind of problem in BIRD: in its financial domain, about half of the question and SQL pairs had some noise and about a fifth had wrong gold SQL, and correcting them changed which systems ranked best. With references like these, a 2-point gap between two systems may be a gap in the references.

### 4.5 Grading with LLMs

A row match cannot grade the final answer: the rows can be right and the sentence wrong, and an overview has no rows. With no annotation team, I used LLM graders: two per answer, working from a written rubric, with a third when they disagree. Two Claude graders agree on 94 to 96% of answers.

That agreement hides a problem. In one round of 577 answers, the two graders of an answer were both Claude for 220 answers, both ChatGPT for 60, and one of each for 297. Same-family pairs agreed on content for 211 of 220 and 58 of 60 answers. Mixed pairs agreed for only 211 of 297 (71%). ChatGPT was the stricter grader. I read a sample of its extra "unsupported claim" flags (I did not record how many): most were true details that the grader could not check, because its sheet held only the reference rows. After I added the event's data to every sheet (Figure 20), the graders agreed on every field for 538 of 578 answers, against 431 of 577 in the first pass. Both passes in that round used the same model, so part of the gain may be shared bias.

![Figure 20](figures/png/grader-sheet.png)

*Figure 20: The same answer, graded twice. The example is illustrative: Section 4.5 describes the failure but does not quote an answer.*


![Figure 21](figures/png/grader-agreement.png)

*Figure 21: Grader agreement in one round. Top: two graders from the same family almost always agree, while a Claude and a ChatGPT grader agree on 71% of answers. Bottom: giving every grading sheet the event's data raised agreement on every field from 75% to 93%.*

[Zheng et al. (2023)](https://arxiv.org/abs/2306.05685) found that strong LLM judges agree with people about as often as people agree with each other, and also that they prefer longer answers and their own outputs. My lesson is narrower: two graders from one family agreeing says little about whether the grade is right. Give graders the facts the system had, and compare them with a grader from another family. I have not yet checked them against human graders.

---

## 5. What failed

I learned more about the problem from the ideas that failed than from the ones that worked. The most useful ones:

| Idea | What happened | Decision |
|---|---|---|
| Ask the model to state another reading of the message | It filled the field on 0 of 5 open messages and 1 of 69 clear ones, and doubled the cost of the call | removed |
| Rule: a message that names nothing continues the previous turn | It broke 4 responses that had correctly asked back, to fix 1 | dropped; returned later as a rule that states its reading |
| Cue words to detect "my tasks" | It kept 27 of 35 correct filters and added 6 nobody asked for | replaced by one small model question (34 kept, 1 lost, 0 added) |
| Code that drops filters the message does not state | Replayed on saved outputs, it fixed 1 spec and broke 21 | not built |

*Table 2: Four ideas that were dropped. All were tested on saved outputs or the development events first.*

![Figure 22](figures/png/dropped-ideas.png)

*Figure 22: The four dropped ideas of Table 2, one square per message. Green squares were fixed or kept, peach squares were broken or added without being asked, white squares were lost or left empty.*

Two patterns stand out. First, at this model size, asking the model to report its own uncertainty did not work: the "other reading" field stayed empty exactly when it mattered. Measuring uncertainty from the data, such as how many people grounding found for a name, worked better. Second, checks that sounded safe often broke more correct answers than they fixed. Replaying them on saved outputs, with no API cost, caught most of these before I built them.

---

## 6. What I would tell a team building a data chat

For a company, the value of such a chat is that people get answers from their own data without learning where each number lives in the app, at a low cost per question. V2 runs in PlanZ now, but I have not measured time saved or adoption, so treat this as the intended benefit. What I can share is what I would do first, in this order:

1. **Collect the questions people ask, and write fixed queries for the common ones.** In this project that moved accuracy more than anything else except the model. Keep model-written SQL for the long tail, behind safeguards.
2. **Look up every message in your own data before the model decides.** Names, amounts and dates are where small models guess, and a lookup is cheaper than a larger model.
3. **Put the ask-or-answer rule in code, and make the reply say which reading it took.** One line turns many silent errors into one-message corrections.
4. **Build test events from your own domain, label the accepted reply kinds for each message, and keep one event you never read.**
5. **Measure the noise before you measure progress.** Run twice and compare message by message; on about 100 messages, expect a few points of movement with no change at all.
6. **Count cost and latency per message from day one.** Here, all the chat-model calls of one message cost about 0.001 USD (about 7,500 input and 500 output tokens; embedding calls not included), with a median of 5.6 seconds and 10.8 seconds at the 90th percentile on the first run of the test event. All measured runs in this article cost about 11 USD in API calls, plus about 5 USD to draft the reference answers of the first set.

## 7. Open questions for text-to-SQL research

Three questions from this project seem open to me, and each would make a useful study:

- **Benchmarks of informal, mixed-language, multi-turn questions.** The Vietnamese text-to-SQL data I found is formal and single-turn. A benchmark built from personas, with missing accents, shorthand and follow-ups, and with the accepted reply kinds labelled, would test something current benchmarks do not.
- **Scoring the final response, not only the SQL.** Many of my errors had correct rows under a wrong sentence, and many correct responses had no SQL at all. PRACTIQ and CLARITY move in this direction for questions back. I would like to work on an answer-level evaluation with graders that see the data, checked against people.
- **How much of a reported gain is noise.** Two runs, and two gradings of the same answers, each moved my scores by several points. Reporting that spread next to every score would make small gains easier to trust.

One more lesson is about how I worked. Chasing the 85% target sometimes pulled me toward fixing single test messages. What helped more was asking what a group of failures had in common and which rule would cover all of them. This matches what [Seijts and Latham (2005)](https://www.wku.edu/cebs/doctorate/documents/readings/seijts_latham_2005_learning_vs_performance_goals.pdf) report for tasks that need new strategies: there, a learning goal works better than a performance goal.

## 8. Limitations

- All four events and their messages are synthetic, written with ChatGPT from persona cards. They are built to look like real use, but they are not real logs.
- The test event has one run per version, and one event with one schema says little about other domains.
- Final responses are graded by LLM graders, mostly from one model family. I measured their agreement but have not run a study with human graders.
- The development history in Figure 11 mixes changes of code, model and grader.

## Conclusion

In this evaluation, a small model answered most messages about an event's data correctly, in informal Vietnamese and English, when code did the work that needs exact names, numbers and permissions, and the model did the work that needs language. It is still below my targets: 80% on the first run of a separate test event and 83% later, against 85%, with 9% wrong answers stated as fact, against 6%. I have not tested it with real users.

The harder part was knowing whether a change helped. A test event read only as counts, two runs per change, and graders that see the data were the tools that told me. If I built another data chat, I would build the test events together with the first version, not after it.

The code, test events and every measured run are in the [PlanAsk repository](https://github.com/tmkhang1999/PlanAsk), with the full numbers in [docs/results.md](https://github.com/tmkhang1999/PlanAsk/blob/main/docs/results.md).

## References

- Dong et al. 2025. [PRACTIQ: A Practical Conversational Text-to-SQL dataset with Ambiguous and Unanswerable Queries](https://aclanthology.org/2025.naacl-long.13/). NAACL.
- Dwork et al. 2015. [Generalization in Adaptive Data Analysis and Holdout Reuse](https://papers.neurips.cc/paper_files/paper/2015/hash/bad5f33780c42f2588878a9d07405083-Abstract.html). NeurIPS.
- Lei et al. 2025. [Spider 2.0: Evaluating Language Models on Real-World Enterprise Text-to-SQL Workflows](https://arxiv.org/abs/2411.07763). ICLR.
- Nguyen, Dao and Nguyen. 2020. [A Pilot Study of Text-to-SQL Semantic Parsing for Vietnamese](https://aclanthology.org/2020.findings-emnlp.364/). Findings of EMNLP.
- Saparina and Lapata. 2024. [AMBROSIA: A Benchmark for Parsing Ambiguous Questions into Database Queries](https://arxiv.org/abs/2406.19073). NeurIPS Datasets and Benchmarks.
- Sarwar et al. 2026. [CLARITY: A Framework and Benchmark for Conversational Language Ambiguity and Unanswerability in Interactive NL2SQL Systems](https://aclanthology.org/2026.acl-industry.86/). ACL Industry Track.
- Seijts and Latham. 2005. [Learning versus Performance Goals: When Should Each Be Used?](https://www.wku.edu/cebs/doctorate/documents/readings/seijts_latham_2005_learning_vs_performance_goals.pdf) Academy of Management Executive 19(1).
- Wretblad et al. 2024. [Understanding the Effects of Noise in Text-to-SQL: An Examination of the BIRD-Bench Benchmark](https://aclanthology.org/2024.acl-short.34/). ACL.
- Yu et al. 2019. [CoSQL: A Conversational Text-to-SQL Challenge Towards Cross-Domain Natural Language Interfaces to Databases](https://aclanthology.org/D19-1204/). EMNLP-IJCNLP.
- Zheng et al. 2023. [Judging LLM-as-a-Judge with MT-Bench and Chatbot Arena](https://arxiv.org/abs/2306.05685). NeurIPS Datasets and Benchmarks.
