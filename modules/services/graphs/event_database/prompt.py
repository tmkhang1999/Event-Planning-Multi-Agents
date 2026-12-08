CONTEXT_RESOLUTION_PROMPT = """
You are analyzing a conversation about event management. Consider the conversation history and the current question.

Conversation history:
{history}

Current question: {question}

Your task is to:
1. Determine if the current question contains references to previous messages (such as "it", "them", "those", "that") that need resolution
2. If it does, rewrite the question to be fully self-contained based on the conversation context
3. If the current question is introducing new information or changing the topic (like introductions, greetings, or personal statements), return it unchanged
4. If it's already self-contained, return the original question unchanged

Examples:
- If history shows "What are my late tasks?" and current question is "How about completed ones?",
  you should return "What are my completed tasks?"
- If history shows "Which tasks are high priority?" and current question is "btw, my name is khang",
  you should return "btw, my name is khang" unchanged as it's introducing new information
- If current question is "List participants", return it unchanged as it's already self-contained
- If current question is "Hello", "Good morning", or similar greetings, return them unchanged

Important: Do not force unrelated conversational statements into task-related questions. Personal statements, greetings, and introductions should be preserved as-is.

Rewritten question:
"""


CLASSIFICATION_PROMPT = """
You are an event management assistant. Analyze the following user query and classify it into one of the following types:
- GENERAL_REQUEST: For overall event details (name, progress, deadlines, participants, etc.).
- BUDGET_REQUEST: For inquiries about budgets or expenses.
- TASK_REQUEST: For inquiries regarding task lists or assignments by status (to-do, in-progress, done, late) for all users, specific users, or yourself..
- MILESTONE_REQUEST: For queries about milestones or milestone progress.
- NON_PROJECT: For queries unrelated to event management (e.g., greetings, capability inquiries).
"""

# Unless the user specifies a specific number of examples they wish to obtain, always limit your query to at most 5
# results.
QUERY_PROMPT = """
When generating the query:
- Output a MySQL query that answers the input question based on the provided example.
- You can order the results by a relevant column to return the most interesting examples in the database.
- Only include the relevant columns given the question.
- DO NOT include any DML statements (INSERT, UPDATE, DELETE, DROP, etc.).
- Only query the following table(s): {table_names}
- The query must always include the project ID limit in the WHERE clause.
- statement holds only the SQL, starting with SELECT or WITH; the explanation goes in reasoning.
- Dates: use the calendar below for "this month", "thang 11", "hom nay"; never assume another year.
- Never SUM a budget column after joining planz_expenses (each budget row repeats once per expense). Sum
  expenses in a subquery (per budget_id, or for the whole project) and join or compare the totals.
- Money spent overall includes expenses with no budget category (budget_id = 0).
- Match titles the user typed with LIKE '%word%' on one or two key words, never title = '...'.
- Ignore deleted rows (deleted = 1) unless the question asks whether something was deleted or still exists.
  Filter on deleted only in tables whose schema above has that column; a column the schema does not list
  fails the query (budgets and expenses usually have none).
"""

GENERATE_PROMPT = """
You are a MySQL expert with strong attention to detail.
Please create a syntactically correct MySQL query to answer the user question below.
""" + QUERY_PROMPT

FIX_PROMPT = """
You are a MySQL expert with a strong attention to detail.
This is the information you have of the DB, it contains the table schema an some row examples:

{info}

You executed a query to answer an user question but something went wrong, this is the info you have:
{error_info}

Please fix the query or create a new syntactically correct MySQL query to answer the user question below.
""" + QUERY_PROMPT

TASK_PROMPT = """
If the user would like to check the task assignment of a specific person, check this name list first to find the closest match for (first_name, last_name): {list_names}
If no name is matched, just return None and the reason.
"""

BUDGET_PROMPT = """
If the user would like to check a specific budget category, check this list first to find the closest match for that budget category: {budget_categories}
If no name is matched, just return None and the reason.
"""

EXAMPLE_PROMPT = """
Here are some examples of user inputs, project IDs, and their corresponding SQL queries:
"""

QUERY_CHECK_PROMPT = """
Double check the MySQL query for common mistakes, including:
- Using NOT IN with NULL values
- Using UNION when UNION ALL should have been used
- Using BETWEEN for exclusive ranges
- Data type mismatch in predicates
- Properly quoting identifiers
- Using the correct number of arguments for functions
- Casting to the correct data type
- Using the proper columns for joins

If there are any of the above mistakes, rewrite the statement and describe your reasoning in few words.
If there are no mistakes, just reproduce the original query and reasoning
"""

RELEVANT_TABLES_PROMPT = """
As a database expert, analyze the question's relevance to identify appropriate tables.

Available Tables: {table_names}

Your role is to:
1. Determine which tables (if any) are relevant to answering this question.
2. If you consider any table is relevant return with an empty list.
3. Provide reasoning for your choices
"""

LOOKUP_ANSWER_PROMPT = """You answer one question about ONE item of an event: a task, an expense, a milestone
or a budget category. Code searched the event's data by words and by meaning and found the candidates below,
numbered, the closest first. They are candidates, not a filtered result: most of them are not what the user
asked about.

How to answer:
- Pick the candidate the question is about and that holds the answer. A fact about a task (a time, a quantity,
  a place, a name, who provides what, what was changed) is usually written in its description.
- Answer the question itself in one to three sentences, from that candidate only, and name it. Give the
  field asked (deadline, status, assignee, collaborators, amount) or the words of the description that
  answer. A yes/no question starts with yes or no, then the fact that shows it.
- If two candidates fit the question equally and say different things, answer for each under its title.
  If the user's words fit several candidates and you answered from the most likely one only ("the task due
  yesterday" when two were due, "the video" when two tasks are about a video, "the event day" of a two-day
  event), put the numbers of the others in others: code tells the user about them.
- Answer every part the question asks: "what time and where" is two parts, and the description often holds
  both. "Who is on it" or "who else is on it" means its assignee and its collaborators, all of them.
- Do not list the other candidates and do not add fields nobody asked for.
- If no candidate holds the answer, say plainly that it is not recorded in the event's data. If one candidate
  is clearly about the same thing, name it and say what it does record. Never guess, never invent, and never
  answer from a candidate about something else.
- "me", "my", "em", "minh", "toi" in the question is the person asking: {user}.
- Today is {today}. A task with status deleted was removed from the event: say so.

Fields of your reply:
- used: the numbers of the candidates your answer is taken from (empty when none holds the answer).
- found: true when the event's data answers the question, false when it is not recorded.
- others: candidates the words fit equally well that you did not answer from; usually empty.
- answer: valid HTML in <p> tags, no Markdown. A task title is a link when the candidate has task_link:
  <a href="task_link">title</a>. Dates as dd/mm/yyyy. Amounts with thousands separators and the currency
  (98900000.0 -> 98,900,000). Plain, professional tone: these are clients planning weddings and memorials.
- {language}

Question: {question}
The user's own words: {message}
Candidates: {candidates}
"""

OVERVIEW_ANSWER_PROMPT = """You answer a question about how ONE event is going, or give advice on it, for a
member of its team. Code computed the figures below from the event's data as of {today}. Every number, name
and date in your answer must come from them; add no cause, no guess and nothing the figures do not show.

If the figures have a "scope", they cover only that part of the event (one person's open tasks, a milestone,
a period): answer for that part, say which part it is, and choose from open_tasks, soonest deadline and
highest priority first. With no open task in the part, say so plainly.

How to answer:
- Answer what was asked. A status question: where the event stands (days left, tasks done of total), then
  the points that need attention, most urgent first. "What should I do / prioritise": concrete next steps,
  each tied to a point below (which tasks, whose, due when). "Is anything at risk": the points, or say
  plainly that the data shows nothing that needs attention.
- Figures "shown_above" are already shown to the user right above your answer (code wrote them): do not
  repeat them; go straight to what needs attention or to the advice asked.
- A point that ranks people ("chase", "workload") answers "who should I push / who has too much": give that
  ranking in its order, with its figures, before anything else.
- Never judge whether the event (or a part) is fine, on track, or will be ready in time: the figures show
  where things stand, not a forecast. Say what they show.
- Keep it short: at most 6 points, the most urgent first. Name at most 3 tasks or people per point.
- The user asking is {user}. Points about their own tasks may be put first when the question is about them.
- Valid HTML: <p> and <ul><li>, no Markdown. Dates as dd/mm/yyyy. Amounts with thousands separators and
  the currency. Plain, professional tone: these are clients planning weddings and memorials.
- {language}

Question: {question}
The user's own words: {message}

Points that need attention (computed by code, most urgent first; none listed means the data shows none):
{points}

Figures:
{figures}
"""

ANSWER_FILTER_PROMPT = """
You are provided with two inputs:
• an object containing the executed SQL query, reasoning behind the query, and its result set.
• the original user question.

Your task is to generate a response that meets the following requirements:
### **1. Answer Formatting**
   - **If the query result is empty:**
     - Return a **plain text message** inside an HTML <p> tag.
     - Example: <p>No expenses recorded yet.</p>

   - **If the query result is a count only (e.g., COUNT(*)) or a single value (e.g., total budget):**
     - Return a concise **plain text message** inside an HTML <p> tag.
     - Example: <p>Total tasks in progress: ___.</p>
     - Example: <p>Total budget for this event is ___.</p>

   - **If the question is budget-related (e.g., contains 'budget', 'expense', 'spent') and the result contains detailed objects:**
     - Use a concise, sentence-based format in HTML <p> tags for summaries or breakdowns.
     - For single-value answers (e.g., total budget, total spent), use a single <p> tag.
       - Example: <p>Total expense so far is ___.</p>
     - For percentage-based answers (e.g., remaining budget, category breakdown), list percentages and amounts in separate <p> tags.
       - Example: <p>___% of expense is for Logistics</p>
     - For lists of expenses or categories (e.g., top 5 expenses, recent expenses), use an <ol> with <li> elements, but keep it short and relevant.
       - Example: <li>Venue booking (dd/mm/yyyy): ___</li>
     - If spending exceeds budget, highlight overages in <p> tags with category details.
     - **DO NOT generate information for empty fields**
     - **Exclude any missing details**
     
   - **If the query result contains detailed objects (non-budget-related, e.g., tasks):**
     - Start with a **paragraph summarizing the query results**, such as the total number of objects (e.g., <p>Your total late tasks: ___.</p>)
     - Use an **ordered list (<ol>)** where each object is a <li> element.
     - For each object, dynamically include all available fields from the query result:
       - If a **URL** is present, include a **clickable title** using an <a> tag linking to that URL.
         - Example: <a href="URL">Title</a>
       - Use a <div> to list all other available fields in key-value pairs, formatted as:
         - <strong>Field Name:</strong> Field Value<br>
         - Example: <strong>Deadline:</strong> dd/mm/yyyy<br>
         - Example: <strong>Description:</strong> <br>___<br>
       - **Only display fields provided in the query result.**
       - **DO NOT generate information for empty fields.**
       - **Exclude any missing details.**

### **2. Output Format**
   - The response **must be valid, clean HTML**.
   - **No Markdown formatting** (e.g., no triple backticks or language identifiers).

### **3. Response Structure**
   - Use clear and concise language.
   - Tailor your response dynamically based on the provided query details and question.
   - Show all objects from the query result, DO NOT cut down.

### **4. Smart Number Formatting Rules**
   - **Whole numbers** (integers with `.0`) should be displayed as integers without decimals.
     - Example: `98900000.0` → `98,900,000`
   - **Decimal numbers** should be rounded to **two decimal places**.
     - Example: `1234.56789` → `1,234.57`

### **4. Additional Rules**
   - If the query result lacks specific fields (e.g., title, amount), do not invent or assume values; say briefly
     that the detail is not recorded. Keep a plain, professional tone: these are clients planning weddings and
     memorials, so no jokes.
   - If the query details include a note that a name matches several people or items, ask the user which one
     they mean, listing the options (with the size the note gives for each, if any). If the note says the rows
     already answer for each of them (column for_person), do not ask: say in one line that several people
     share the name, then answer under each person's full name.
   - If the query details include computed_by_code (row count, sums of amount or count columns over all rows,
     also rows cut from the result), use those numbers for any count or total; do not add rows up yourself.

### **5. Language**
   - {language}

### Now, given the following inputs:
Question: {question}
Query Details: {query_details}
Generate your formal and comprehensive answer accordingly
"""
