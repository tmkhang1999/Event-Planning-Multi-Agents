# API

Part of the PlanZ backend docs; start from the [README](../README.md).

## Calling the API

For the team that calls this service. Everything else in this file is about how it works inside.

- **Address:** `http://<server>:9000` with `docker-compose.yml` (put HTTPS in front of it before it leaves a private network). `GET /healthcheck` needs no key and says whether the service is up.
- **Every request and response is JSON.** `GET /docs` lists every route with its fields and has an "Authorize" button to try them.
- **The key:** one value, given to you out of band. Keep it on your server. Never put it in a web page or a mobile app.

**Way 1: from your server (use this unless a browser must call directly).** Add one header:

```bash
curl -X POST http://<server>:9000/chat \
  -H "X-API-Key: $PLANZ_AI_KEY" -H "Content-Type: application/json" \
  -d '{"conversation_id": null, "project_id": "7", "user_id": 3,
       "workspace_link": "https://app.example/", "message": "Viec nao dang tre?"}'
```

```json
{"conversation_id": "b0c1...", "message": "<p>3 viec dang tre: ...</p>", "trace_id": 412}
```

- You have already checked that user 3 may open project 7; this service takes your word for both ids.
- `conversation_id`: send `null` to start, then send back the id you got, so follow-ups ("only the late ones") work. History is kept per project, user and conversation for 90 days.
- `message` in the answer is HTML limited to plain tags (`p`, `ul`, `li`, `a`, `strong`, `em`, `br`, tables); show it as HTML.
- Optional: `X-PlanZ-User: <user id>` on routes whose body names no user (`/try`, `/schedule`, `/events/...`), so each of your users gets their own rate limit instead of sharing yours.

**Way 2: from the browser.** Your server asks for a token for the signed-in user and gives it to the page; the page calls this service with it.

```bash
# on your server, after your own permission check
curl -X POST http://<server>:9000/auth/token \
  -H "X-API-Key: $PLANZ_AI_KEY" -H "Content-Type: application/json" \
  -d '{"project_id": 7, "user_id": 3, "workspace_id": "default", "ttl_s": 900}'
# -> {"token": "eyJ...", "token_type": "Bearer", "expires_in": 900}
```

```javascript
// in the page
const answer = await fetch("https://<server>/chat", {
  method: "POST",
  headers: {"Authorization": `Bearer ${token}`, "Content-Type": "application/json"},
  body: JSON.stringify({conversation_id, project_id: "7", user_id: 3, workspace_link, message}),
});
if (answer.status === 401) { /* the token expired: get a new one from your server and retry once */ }
```

- The token works only for the project, user and workspace it was made for; a request that names another gets 403.
- `ttl_s` is 60 to 3600 seconds, 900 when left out. Give at least one of `project_id`, `user_id`, `workspace_id`.
- The page's origin must be in `PLANZ_CORS_ORIGINS` on this server.

**What an error means.** Every error body has the same three fields: `{"error": "rate_limited", "message": "Too many requests: ...", "detail": ...}`. Branch on `error` (`unauthorized`, `forbidden`, `not_found`, `conflict`, `too_large`, `invalid_request`, `rate_limited`, `internal_error`, `unavailable`, `request_timeout`, or a model code such as `model_unavailable`) and show `message`. `detail` is what older versions sent (text, or for 422 the list of fields) and stays for clients that read it.

| Status | Meaning | What to do |
| --- | --- | --- |
| 401 | No key or token, a wrong key, or an expired or invalid token (`detail` says which) | Way 1: check the header. Way 2: get a new token and retry once. |
| 403 | The token is for another project, user or workspace, or the route is for operators | Do not retry; the request names something the token does not cover. |
| 409 | A `choice` whose options are no longer open | Disable those buttons; the user asks again. |
| 413, 422 | The request is too long or a field is missing or malformed (`detail` names the field and the limit) | Fix the request. |
| 429 | Too many requests from this caller this minute (`Retry-After` header, seconds) | Wait, then retry. |
| 500 | The request failed inside the service (`detail` names the kind of error) | Report it with the time of the call; the server log has the rest. |
| 503 | The AI model or the service is unavailable, or sign-in is not configured | Retry in a few minutes. |
| 504 | No answer within the time limit | Retry once. |

The routes: `/chat`, `/report` and `/chat/feedback` for a stored project; `/try`, `/schedule`, `/description`, `/dependency`, `/budget_category` for planning a new event; `/templates`, `/events/...`, `/dates/...` for the template planner. Bodies are shown below and in `/docs`.


### Options in chat answers

When a message fits several things in the event (three people share a first name, a name is misspelled, the words fit two tasks), `/chat` returns the candidates as `options`, so the page can show buttons and the user does not have to type a second time. The candidates always come from the event's data, never from the model, and a click is resolved on the server by its key. Two more cases use the same field: a first message that names nothing ("sao r a", "any news?") gets `mode: "required"` with the parts of the event the data has something for (overall status, the asker's own tasks, budget, deadlines in the next 7 days, each with its figure as `detail`), and a follow-up that could mean the part the previous turn was about or the whole event ("con bn tien") is answered for one reading and offers the other as one `suggested` item ("The whole event" or "Only category Venue").

```javascript
// request: two optional fields
{conversation_id, project_id: "7", user_id: 3, workspace_link, message,
 accept_options: true,                       // this client draws buttons
 choice: {id: "ch_3f9a1c", key: "2"}}        // only when the user clicked an option; message may be ""

// response: two more fields, both null on an ordinary turn
{conversation_id, message: "<p>...</p>", trace_id,
 picked: null,                               // {id, key} when this turn answered an option, clicked or typed
 options: {id: "ch_3f9a1c", mode: "required", question: "\"Mai\" fits several people. Which one do you mean?",
           allow_text: true,
           items: [{key: "1", label: "Mai Tran", detail: "14 tasks", type: "person"},
                   {key: "2", label: "Mai Le", detail: "3 tasks", type: "person"}]}}
```

- **What to draw.** Always show `message`, then one button per item (`label`, with `detail` under it). `mode: "required"`: the chat cannot answer without a pick and `message` is the question. `mode: "suggested"`: `message` is an answer, or a question the chat asked in its own words; show `question` as a small line above the buttons ("did you mean", "quick pick"). `detail` is the one fact that tells the items apart: a row count, a person's role, or an expense's date and amount; it can be empty. `label`, `detail` and `question` are plain text, not HTML. `type` is `person`, `task`, `expense`, `category`, `milestone`, `role` or `reading`, for an icon. There are 1 to 6 items.
- **A click.** Send the next `/chat` request with `choice` (the `id` of the options and the item's `key`) in the same conversation. The answer is a normal chat answer and can carry new options.
- **Typing instead.** The input stays usable. Keys are "1" to "n" in the order shown; a typed number ("2") or the exact label picks that option (a label two items share picks neither), and the answer's `picked` says which one, so the page can mark it. Anything else is a normal message.
- **One turn only.** Options belong to the answer that carried them; they do not expire with time. After the next answered message of that conversation, a click on them gets `409` ("This choice is no longer open"): disable old buttons once the user has answered. A request that fails (429, 5xx) or a refused click changes nothing: the options that were open stay open.
- **A client that does nothing.** Without `accept_options` the same question arrives in `message` as a numbered list, so a page that knows nothing about options keeps working; `options` can be ignored.

`demo/chat/` is a small page that shows all of this (plain HTML, CSS and JavaScript, no build step). Its mock mode needs no server: `python -m http.server --directory demo/chat`. To try it on the real chat code with a sample event, see `evals/chat_server.py`.

## Example requests

```python
# Suggest an event from a short brief
client.post("/try", json={
    "conversation_id": "user123",
    "message": "Plan a baby shower at home for 20-40 guests on March 25, 2025",
})

# Ask about a stored project
client.post("/chat", json={
    "conversation_id": "user123",
    "project_id": "1",
    "user_id": 66,
    "workspace_link": "https://testing.com/",
    "message": "Show me all tasks that are currently in progress",
})

# Assign budget categories to tasks
client.post("/budget_category", json={
    "message": ["Venue scouting and selection", "Catering arrangement", "Live music booking"],
})
```

```python
# Build a schedule, then edit it in the same conversation
client.post("/schedule", json={"conversation_id": "user123",
                               "message": '{"purpose": "dam cuoi", "guests": "300", "budget": "350tr"}'})
client.post("/schedule", json={"conversation_id": "user123",
                               "message": '{"Additional information": "Bo dong in thiep, them thue MC 1tr5"}'})
```

```python
# Rate a chat answer: /chat returns conversation_id and trace_id
client.post("/chat/feedback", json={"conversation_id": "user123", "trace_id": 412, "rating": "down",
                                    "comment": "sai han chot", "project_id": "1", "user_id": 66})
```

Request formats for every endpoint are in `modules/routers/models.py`.

## Traces and error analysis

Every model step (chat resolve / classify / generate query / answer, plus each query run with its SQL checks; intake classify / extract / suggest, schedule budget advice / generate / check revise / budget revise / summary / edit, command bar, questions) writes one row to a `traces` table: workflow, step, model, a hash of the prompt, input, output, code checks (for example `deadlines_parse`, `within_budget`, `understood`), latency and errors. Command-bar traces also get the user's outcome: `confirmed`, `rejected`, `stale` or `failed`.

The table lives in `PLANZ_TRACE_DB` (default: the state DB). `PLANZ_TRACES=off` stops recording; if SQLite cannot be opened, recording turns itself off and `/traces` says why. Traces contain user text and event data: keep the file private and do not commit it.

**Tokens and cost.** Every chat model built in `llm.py` carries a callback that adds the prompt and completion tokens of each call to the trace span it runs in, so a trace row also has `llm_calls`, `prompt_tokens`, `completion_tokens` and `cost_usd`. Prices come from `PLANZ_LLM_PRICES`, USD per million tokens as `model=input/output`, comma-separated (`gpt-6-luna=0.10/0.40,gemma4:12b=0/0`; the numbers here are an example, take the real ones from the provider's price page). A dated model name uses the price of its family; a model with no price is counted in tokens and its cost stays empty, as does the cost of a step that mixes priced and unpriced calls. Cached-input discounts are not applied, so the figure is an upper estimate. `GET /traces/usage?days=7` sums calls, tokens and cost per workflow and model. Model calls made outside a trace span (`/description`, `/dependency`, `/budget_category`) are not counted.

**Feedback.** `/chat` returns `trace_id` (the newest trace the turn wrote; `null` when traces are off) next to `conversation_id`. `POST /chat/feedback` stores `rating` (`up` or `down`) and an optional `comment` against either id; `GET /traces/feedback` lists them with counts. A rating that cannot be saved answers 503 instead of being dropped. A `trace_id` that belongs to an answer for another project or user is not attached: the rating is saved under the `conversation_id` alone, or refused with 404 when no `conversation_id` was sent.

**Retention.** Traces older than `PLANZ_TRACE_RETENTION_DAYS` days (default `90`, `0` keeps them for ever) are deleted, at most once a day, when a new trace is recorded. Feedback rows are kept.

Weekly loop (about 30 minutes):

1. Set `PLANZ_TRACE_ADMIN=1` (the review API is off by default: traces hold every project's text, so a project token does not open it).
2. `GET /traces/sample?n=30&workflow=schedule` returns unreviewed traces at random; `GET /traces?outcome=rejected` lists what users turned down.
3. For each one, `POST /traces/{id}/review` with a short `failure_type` (`"ok"` if nothing is wrong) and a note.
4. `GET /traces/failure-types` counts the labels. Turn the top ones into `tests/failure_set.json` cases and, where possible, a code check, not a longer prompt.
