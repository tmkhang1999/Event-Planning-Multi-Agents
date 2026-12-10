<!--
Medium version, cut from lessons-text-to-sql.md (the full version for the author's site). Same numbers and
figures; when one changes, change both. Before publishing: Vitex Software agrees to publication.
Figures: the PNGs named in the image links below, from report/figures/png/ (Medium takes no SVG).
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

Here is where it ended up. On the first development set, the score went from 20% for the first version to 89%. On a separate test event whose messages I never read, the first run scored 80% (288 of 360 messages), with 9% wrong answers stated as fact. A later revision reached 83% on the same event, with wrong answers still at 9%. Neither target is reached yet. One message costs about 0.001 USD and takes a median of 5.6 seconds on gpt-6-luna. V2 now runs in PlanZ with real users. These numbers come from synthetic events graded by LLMs, and real users ask in more ways than any test set covers, so they are a check, not a guarantee.

![Figure 1](figures/png/demo.png)

*Figure 1: Two conversations from a synthetic test event, redrawn from saved answers and translated from Vietnamese (the translations are mine; users typed in shorthand, often without accents), and the list of 26 tasks is cut to two. Left: the chat asks which of two people named Linh is meant, then states the reading it took. Right: shorthand without accents and two follow-ups.*

Measuring turned out to be harder than building the chat, and I think it is the most useful part for other teams.

---

## 1. Why ordinary text-to-SQL was not enough

Text-to-SQL means translating a question in plain language into a database query. Three things made my questions hard, and none of them is about SQL syntax.

**The language.** Users mix Vietnamese with and without accents, English words and shorthand: "pic" for the person in charge, "cv" for tasks, "tre" for late, "15tr" for 15 million dong.

**The conversation.** On the largest test event, 41% of the messages are follow-ups like "only the late ones" or "and for decor?". The right query depends on the previous turn.

**Unclear questions.** "Linh's open tasks" is clear to the user, but the event has two people named Linh. "Remind everyone who is late" asks for something a read-only chat cannot do.

I read the design of the main public benchmarks to see whether one would tell me how my chat would do, and did not run my system on them, because none matches this setting. [Spider 2.0](https://arxiv.org/abs/2411.07763) is English and single-task. [CoSQL](https://aclanthology.org/D19-1204/) and [PRACTIQ](https://aclanthology.org/2025.naacl-long.13/) have dialogues and unclear questions, but in English. The [Vietnamese version of Spider](https://aclanthology.org/2020.findings-emnlp.364/) is a careful human translation, so its questions read like textbook questions, not chat messages.

There is a second difference. Most benchmarks score the SQL. My users never see it. They read a sentence and a list, so a correct query under a wrong sentence is a wrong answer for them, and sometimes the correct response has no SQL at all: "Which Linh do you mean?" So I built my own test events (Section 4).

---

## 2. Designing around a small model

The first version gave the model the database schema and asked it to write SQL for every message. It answered 20% of the first development set correctly. The design I ended with follows one rule: **the model handles language and intent, and code handles as much of the name matching, query building, arithmetic and access control as it can.** The model still makes decisions, but each one is small, and code checks it.

![Figure 2](figures/png/pipeline.png)

*Figure 2: How one message is answered. Lilac steps are plain code, peach steps are model calls. Code finds what the message may refer to; the model chooses one action; code checks that choice and sends findings back; then code runs a fixed query, or guards and runs the model's SQL (a separate model call, up to three attempts), on this event's data only. A last model call writes the reply from the rows.*

### 2.1 Fixed queries first

Most questions in an event app are the same few questions with different filters: what is late, who owns what, how much is left in a category. I wrote nine fixed queries by hand, from budget summary to task lists and members.

The model does not write these queries. In one call, which I call the action step, it chooses what to do: run a fixed query, write its own SQL, ask a question back, or reply without data. For a fixed query, it fills a short structured description, which I call a spec: the subject, a person, a status, a date range. Code then matches the names against the event's data, binds every value as a parameter and runs SQL written by hand. Model-written SQL is kept for what the fixed queries cannot express; after several rounds it fell from 11 to 12% of the messages on the second development event to 2 to 3% (Figure 3).

![Figure 3](figures/png/fixed-queries.png)

*Figure 3: The action step picks one of nine hand-written queries, writes its own SQL only when none fits, or answers without data. The share of model-written SQL fell from 11-12% to 2-3% on the second development event.*

### 2.2 Grounding and follow-ups

Many wrong answers came from the model guessing what a word refers to. Is "decor" a task, a budget category or an expense? So before the model sees a message, code looks up its words in the event's own data and adds what it finds to the prompt. I call this grounding. It finds people by first name (listing everyone who shares it), titles, Vietnamese date expressions and amounts, and a second search over one embedding per task catches synonyms and facts kept only in notes (Figure 4).

![Figure 4](figures/png/grounding.png)

*Figure 4: Grounding on a real message. Code finds both people named Linh before the model reads it; the same step turns "hom 18" and "1tr5" into a date and an amount.*

For a follow-up, the action step also sees the last turns, the previous spec and the items the previous answer showed. Most follow-ups are the previous spec with one field changed: "only the late ones" after a list of open tasks keeps the person and the status and adds the overdue filter; "and for decor?" swaps the category.

### 2.3 Checks and safeguards

After the model chooses, code compares the choice with the message. Each finding is one line sent back to the model, which decides again, at most twice. For example, the message names "this week" but the spec has no date filter, or "chua assign" (not assigned) did not set the "no owner" filter. Each check is a rule for a kind of message, not a patch for one message, and I kept a check only if it fired on the messages it was meant for and almost nowhere else. Figure 5 shows the loop for the first example.

![Figure 5](figures/png/checks.png)

*Figure 5: The checks loop on one example. The check finds a time word and no date filter; the model decides again, at most twice, and may keep its choice.*

When the model writes SQL, code parses it with [sqlglot](https://github.com/tobymao/sqlglot) first. It runs only if it is a single SELECT on allowed tables, with listed functions and this event's filter, and code rewrites every table into a view of this project before running it read-only with a time limit. These are risk mitigations against injection, unit-tested but not independently security-tested.

### 2.4 One message from start to finish

Here is a real trace from a test event (a company year-end party), the conversation in Figure 1 (left):

1. The user asks "Linh con nhung viec gi chua hoan thanh?" (which tasks does Linh still have open?). Grounding finds two people named Linh, an HR specialist and an agency coordinator, so the chat asks which one is meant.
2. The user answers "Linh ben nhan su cong ty nhe, chi lay nhung viec den han tu gio den het tuan sau thoi" (the Linh in company HR, and only tasks due from now to the end of next week). Grounding matches "Linh ben nhan su" (Linh in HR) to one person by the role words.
3. The action step chooses a fixed query and fills the spec shown below.
4. The checks find nothing. Code builds a parameterized query from the spec and gets two rows; the model never sees this SQL.
5. The reply opens with "I read this as: Linh = Linh Tran Khanh" and lists the two tasks.

The spec of step 3, copied from the trace (accents removed from the name):

```json
{"subject": "tasks", "person": "Linh Tran Khanh", "person_part": "assignee",
 "status": "open", "date_from": "2026-12-03", "date_to": "2026-12-13"}
```

That turn took 5.9 seconds and about 8,100 input and 700 output tokens.

![The two chats of Figure 1 in the original Vietnamese](figures/png/demo-vi.png)

*The two chats of Figure 1 in the original Vietnamese, as tested.*

### 2.5 How the score moved

![Figure 6](figures/png/dev-history.png)

*Figure 6: Development history on the first development set (250 messages, tuned on throughout). Code, model and grader changed at different steps, so the steps are not clean estimates of what each change did.*

With the same model (gpt-4o-mini), fixed queries and the action step took the first set from 20% to 52%. Switching to gpt-6-luna took it to 79%, the largest single step. Grounding and the checks added the rest, to 89%. Both the model and the system around it mattered.

---

## 3. When to ask and when to answer

A chat that never asks back will give some confident wrong answers. A chat that asks too often is tiring. PRACTIQ and [CLARITY](https://aclanthology.org/2026.acl-industry.86/) both show that current LLM systems struggle here. In my test events, unclear messages fell into three groups:

- **A shared name or a missing referent:** "Linh's tasks" with two Linhs. The data shows the candidates.
- **An open scope:** "how much is left?" right after a turn about the decor category: decor, or the whole event?
- **A vague message:** "sao r a" (how is it going?) or "any news?".

### 3.1 The rule

At first the model decided when to ask, and it asked on 16 of 216 clear messages. A little reasoning in the action step brought that to 2 of 216, at about 1.5 seconds per message. Then I moved the rest of the decision into code.

![Figure 7](figures/png/ask-or-answer.png)

*Figure 7: The core ask-or-answer rule. Code picks the branch; the model only writes the answer or the question.*

1. **One clear reading: answer, and say which reading was taken.** A reading is clear when the previous turn was about that name, when a follow-up names nothing new and the previous turn had one subject, or when role words follow a shared name ("Linh ben nhan su"). Because the reply states its reading, the user sees a wrong guess at once and can correct it.
2. **A few candidates with short answers: answer for each.** My limits, chosen by judgment, are three people and ten rows in total.
3. **Otherwise: ask one focused question**, with the candidates as options.

Answering for every candidate is reasonable because the chat only reads data. In a system that writes data or moves money, I would ask more often.

### 3.2 Options instead of a typed answer

A question back costs the user one more message, and that message can be unclear again ("the other Mai"). When the candidates are known from the data, the chat sends them as options the page shows as buttons.

![Figure 8](figures/png/options.png)

*Figure 8: Options the user can tap instead of typing, from saved test runs, translated from Vietnamese. Left: a vague first message gets the parts of the event with something to report, written by code without a model call. Right: one option per person who shares the name, with their role.*

The options always come from code, never from the model. A tap sends back the option's key, and the server applies what that option meant when it was offered, so the model does not have to read a second free-text reply. In a scripted test (16 short conversations), all 6 questions about a shared first name came with options, and all 5 picks the script made were answered with the right figure. That is a small check, but it removes one common way for the user's second message to go wrong.

### 3.3 What it fixed and what it did not

On the test event, the chat handled all 16 messages with a shared name or a missing referent correctly. Vague messages and open scopes were weak: 2 of 10 and 1 of 11. Without reading that event's messages, its counts per question type and per path pointed to the overview path, and the same failures on the development events showed why: these messages were answered as if they were clear, and the reply did not say which reading it took. This is also most of why overviews scored 29%.

The fix was again a rule for a kind of message: a first message with no topic gets the options on the left of Figure 8, and a count right after a turn about one part states its reading and offers the other scope. On a probe set of 60 messages, written after I saw the failures, correct responses went from 62% to 78% (13 became correct, 3 incorrect, sign test p = 0.021). On the test event the score went from 80% to 83% (26 and 15, p = 0.12), and overviews from 7 to 16 of 24. The overall gain is not conclusive, and I count the 83% as weaker evidence than the first 80%, because by then the test event's counts had shaped my work.

---

## 4. How I measured progress

Before the scores, here is what the chat was tested on. There are four synthetic events (Figure 9): a wedding, a conference, a year-end party and a road race, with 250, 119, 120 and 360 messages, 849 in total. Each has its own people, tasks, expenses and milestones. The messages fall into eleven question types, from small talk and requests for data the event does not store to counts, rankings and overviews, with 24 to 60 messages per type on the largest event (Figure 12). They look like the messages in Section 1, not like textbook questions: "con bn cv tre ma chua co pic" ("how many late tasks have no owner?"), "10tr la coc hay thanh toan het r a" ("is the 10 million a deposit or the full payment?") and, after a list of tasks, "and for decor?".

### 4.1 What counts as correct

Every test message is labelled with the kinds of reply that count as correct: an answer, an answer under a stated assumption, a question back, "this is not stored", a refusal of a write request, or small talk. A response is **correct** when it is one of these kinds and its content matches the event's data. I also count **wrong stated as fact**, an incorrect answer the user has no reason to doubt (my limit is 6%), and **correct or safe**, which adds questions back and plain replies that do not mislead.

### 4.2 Four events, and why a held-out set does not stay held out

I built four synthetic events, each with its own people, tasks and messages, written with ChatGPT from persona cards (an HR manager, a finance lead, an agency coordinator) with quotas per question type. They cover most of the questions I expect from PlanZ users and give a repeatable test without customer data. They do not show how the chat does with real users.

![Figure 9](figures/png/lifecycle.png)

*Figure 9: The four test events and how each was used. A set stops being a test set once its failures shape the code.*

The held-out event shows the main trap. Measured without reading its messages, it scored 81 to 82%. Then I read its failures and fixed them, and it went to 88 and 91%. That number is no longer an estimate for a new event. [Dwork et al. (2015)](https://papers.neurips.cc/paper_files/paper/2015/hash/bad5f33780c42f2588878a9d07405083-Abstract.html) explain why: each decision based on a holdout score leaks information from it (Figure 10).

![Figure 10](figures/png/held-out.png)

*Figure 10: The held-out event before and after I read its failures, and the fourth event on its first run. The middle bars are tuning scores. The interval is 95% and is likely too narrow.*

So the fourth event is three times larger (360 messages) and has a strict rule: run it, read the counts, and stop. Its first run scored 80% (95% interval 76 to 84%), close to the held-out event before I read it. Wrong stated as fact was 9%, above my 6% limit. That is the result I trust most, but it is one synthetic event with one schema, and its messages come in conversations, so the interval is likely too narrow (Figure 11).

![Figure 11](figures/png/target-result.png)

*Figure 11: First run on the fourth event (360 messages) against the two targets from the start of the article. Both were missed: 80% against 85% correct responses, and 9% against a limit of 6% wrong stated as fact.*

![Figure 12](figures/png/question-types.png)

*Figure 12: Correct responses per question type on the test event (first run, 360 messages). Overviews and counts are the weak types. "Write request (declined)" means the chat correctly refused to change data.*

The 80% includes small talk, data the event does not store, and write requests, where the chat did well (70 of 72). On the eight types that ask about the event's data, it was 218 of 288 (76%). For someone deciding whether to rely on the chat instead of the app's screens, that is the more useful number.

### 4.3 The same system gets different scores

Before I trusted any change, I measured how much a score moves when nothing changes.

![Figure 13](figures/png/noise.png)

*Figure 13: Two sources of variation, each measured twice on about 120 messages: the same answers graded twice, and the same code run twice. The lines join two observed scores; they are not intervals.*

Grading the same 120 answers twice gave 96 and then 102 correct. Running the same code twice gave 102 and 104, with 8 messages correct in one run only, and only 30 of 119 answers worded the same. So each version now runs twice, and I compare it with the previous one message by message, with a sign test. Several changes that looked like gains of 3 to 5 points did not survive this.

The references can be wrong too. On the held-out event, two answer keys written independently differed on 32 of 120 messages, mostly extra detail or a second fair reading. [Wretblad et al. (2024)](https://aclanthology.org/2024.acl-short.34/) found worse noise in BIRD, enough to change which systems ranked best.

### 4.4 Grading with LLMs

A row match cannot grade the final answer: the rows can be right and the sentence wrong. So two LLM graders score each answer from a written rubric, with a third when they disagree. Two Claude graders agree on 94 to 96% of answers, but that hides a problem. In one round of 577 answers, same-family pairs agreed on content for 211 of 220 (Claude) and 58 of 60 (ChatGPT) answers, while mixed pairs agreed for only 211 of 297 (71%). Many of ChatGPT's extra "unsupported claim" flags were true details it could not check, because its sheet held only the reference rows. After I added the event's data to every sheet, agreement on every field rose from 431 of 577 to 538 of 578 answers, though both passes used the same model (Figure 14).

![Figure 14](figures/png/grader-sheet.png)

*Figure 14: The same answer, graded twice. The example is illustrative: the text describes the failure but does not quote an answer.*

![Figure 15](figures/png/grader-agreement.png)

*Figure 15: Grader agreement in one round. Top: two graders from the same family almost always agree, while a Claude and a ChatGPT grader agree on 71% of answers. Bottom: giving every grading sheet the event's data raised agreement on every field from 75% to 93%.*

My lesson: two graders from one family agreeing says little about whether the grade is right. Give graders the facts the system had, and compare them with another family. I have not yet checked them against human graders.

---

## 5. What failed

I learned more from the ideas that failed than from the ones that worked:

| Idea | What happened | Decision |
|---|---|---|
| Ask the model to state another reading of the message | Filled on 0 of 5 open messages and 1 of 69 clear ones; doubled the cost of the call | removed |
| A message that names nothing continues the previous turn | Broke 4 responses that had correctly asked back, to fix 1 | returned later as a rule that states its reading |
| Cue words to detect "my tasks" | Kept 27 of 35 correct filters and added 6 nobody asked for | replaced by one small model question (34 kept, 0 added) |
| Code that drops filters the message does not state | Replayed on saved outputs: fixed 1 spec, broke 21 | not built |

*Table 1: Four ideas that were dropped, all tested on saved outputs or the development events first.*

![Figure 16](figures/png/dropped-ideas.png)

*Figure 16: The four dropped ideas of Table 1, one square per message. Green squares were fixed or kept, peach squares were broken or added without being asked, white squares were lost or left empty.*

At this model size, asking the model to report its own uncertainty did not work: the field stayed empty exactly when it mattered. Measuring uncertainty from the data, such as how many people share a name, worked better. And checks that sounded safe often broke more than they fixed; replaying them on saved outputs, at no API cost, caught most of these before I built them.

---

## 6. What I would tell a team building a data chat

The intended value is that people get answers from their own data without learning where each number lives in the app, at a low cost per question. V2 runs in PlanZ now, but I have not measured time saved or adoption. What I would do first:

1. **Collect the questions people ask, and write fixed queries for the common ones.** Here that moved accuracy more than anything except the model.
2. **Look up every message in your own data before the model decides.** A lookup is cheaper than a larger model.
3. **Put the ask-or-answer rule in code, and make the reply say which reading it took.**
4. **Build test events from your own domain, and keep one you never read.**
5. **Measure the noise before you measure progress.** On about 100 messages, expect a few points of movement with no change at all.
6. **Count cost and latency per message from day one.** Here: about 0.001 USD for all chat-model calls of a message (about 7,500 input and 500 output tokens, embeddings not included), a median of 5.6 seconds and 10.8 at the 90th percentile.

For text-to-SQL research, three questions seem open to me: benchmarks of informal, mixed-language, multi-turn questions with the accepted reply kinds labelled; scoring the final response, not only the SQL, with graders that see the data and are checked against people; and reporting run-to-run spread next to every score. One more lesson was about how I worked: chasing the 85% target pulled me toward fixing single messages, and what helped more was asking what a group of failures had in common. [Seijts and Latham (2005)](https://www.wku.edu/cebs/doctorate/documents/readings/seijts_latham_2005_learning_vs_performance_goals.pdf) report the same for tasks that need new strategies: a learning goal works better than a performance goal.

## Limitations

- All four events are synthetic, written with ChatGPT from persona cards, not real logs.
- One test event with one schema says little about other domains.
- Final responses are graded by LLMs, mostly from one family, not yet checked against human graders.

## Conclusion

In this evaluation, a small model answered most messages about an event's data correctly, in informal Vietnamese and English, when code did the work that needs exact names, numbers and permissions, and the model did the work that needs language. It is still below my targets: 80% on the first run of a separate test event and 83% later, against 85%, with 9% wrong answers stated as fact, against 6%. I have not tested it with real users.

The harder part was knowing whether a change helped. A test event read only as counts, two runs per change, and graders that see the data were the tools that told me. If I built another data chat, I would build the test events together with the first version, not after it.

The code, test events and every measured run are in the [PlanAsk repository](https://github.com/tmkhang1999/PlanAsk). A longer version of this article, with more detail on each part, is on my site.

## References

- Dong et al. 2025. [PRACTIQ: A Practical Conversational Text-to-SQL dataset with Ambiguous and Unanswerable Queries](https://aclanthology.org/2025.naacl-long.13/). NAACL.
- Dwork et al. 2015. [Generalization in Adaptive Data Analysis and Holdout Reuse](https://papers.neurips.cc/paper_files/paper/2015/hash/bad5f33780c42f2588878a9d07405083-Abstract.html). NeurIPS.
- Lei et al. 2025. [Spider 2.0: Evaluating Language Models on Real-World Enterprise Text-to-SQL Workflows](https://arxiv.org/abs/2411.07763). ICLR.
- Nguyen, Dao and Nguyen. 2020. [A Pilot Study of Text-to-SQL Semantic Parsing for Vietnamese](https://aclanthology.org/2020.findings-emnlp.364/). Findings of EMNLP.
- Sarwar et al. 2026. [CLARITY: A Framework and Benchmark for Conversational Language Ambiguity and Unanswerability in Interactive NL2SQL Systems](https://aclanthology.org/2026.acl-industry.86/). ACL Industry Track.
- Seijts and Latham. 2005. [Learning versus Performance Goals: When Should Each Be Used?](https://www.wku.edu/cebs/doctorate/documents/readings/seijts_latham_2005_learning_vs_performance_goals.pdf) Academy of Management Executive 19(1).
- Wretblad et al. 2024. [Understanding the Effects of Noise in Text-to-SQL: An Examination of the BIRD-Bench Benchmark](https://aclanthology.org/2024.acl-short.34/). ACL.
- Yu et al. 2019. [CoSQL: A Conversational Text-to-SQL Challenge Towards Cross-Domain Natural Language Interfaces to Databases](https://aclanthology.org/D19-1204/). EMNLP-IJCNLP.
