# PlanZ Multi-Agent Event Planning

**Event agencies need quick answers while they plan. This assistant suggests events, builds schedules with budgets, and answers questions about stored events.**

An early version of the AI backend of PlanZ, built by [Khang Tran](https://tmkhang1999.github.io) at Vitex Software. [Portfolio](https://tmkhang1999.github.io) &middot; [Projects page](https://tmkhang1999.github.io/projects.html) &middot; [PlanZ product](https://www.planz.ai/en/)

<img src="assets/event_schedule.png" width="100%" alt="A generated event schedule with tasks and budgets."/>

**Figure 1.** A schedule that the Event Planner agent generated from a short brief.

## Overview

Planning an event means many small decisions about dates, tasks, budgets and suppliers, and agency staff need trustworthy answers fast. PlanZ is a product of Vitex Software. Khang Tran led its AI backend, which is built with LangGraph. This repository is an early public version of that backend. It has four parts. An Event Suggester asks for missing details and proposes events. An Event Planner writes the tasks, timeline and budget. An Event Database agent answers questions about stored events with SQL. Utility tools sort budgets, find task dependencies and write reports.

The production PlanZ is not open source. It handled hundreds of requests a day, and agent failures fell from about 15% to about 5% (an estimate from monitoring) after tracing in LangSmith, structured outputs and retries. These numbers come from the production system. This early version uses MySQL or MariaDB.

## System architecture

Specialized agents handle the different parts of event planning, and one FastAPI service exposes them.

<img src="assets/planz-agents.svg" width="100%" alt="Animated sketch of the three agents: the Event Suggester classifies a request and suggests options, the Event Planner checks the budget, writes the schedule and sums up the event, and the Event Database classifies a question, writes and runs SQL, and answers in words."/>

**Figure 2.** The three agents in this repo and the path each request takes.

```
+-----------------+  +----------------+  +------------------+  +------------------+
| Event Suggester |  | Event Planner  |  | Event Database   |  | Utility Tools    |
| Suggests events |  | Creates task   |  | SQL chatbot that |  | - Budget         |
| from the user's |  | schedules and  |  | answers project  |  |   categorization |
| requirements    |  | budgets        |  | questions        |  | - Dependencies   |
|                 |  |                |  |                  |  | - Descriptions   |
+--------+--------+  +-------+--------+  +--------+---------+  +---------+--------+
         |                   |                    |                      |
         +-------------------+----------+---------+----------------------+
                                        |
                +-----------------------v-----------------------+
                |                    FastAPI                    |
                |       API endpoints for the agents above      |
                +-----------------------------------------------+
```

## Core components

### 1. Event Suggester
Analyzes user requirements and suggests appropriate event types and details.

**Main features:**
- Classifies user queries as general or event-related
- Extracts event requirements (budget, guests, theme, etc.)
- Generates event suggestions for unspecified details

![img.png](assets/detail_suggestion.png)

### 2. Event Planner
Creates detailed event schedules with tasks, timelines, and budgets.

**Main features:**
- Generates task schedules for before, during, and after the event
- Recommends budgets based on event details
- Updates existing schedules with additional information
- Summarizes events with appropriate categorization

![img.png](assets/event_schedule.png)

### 3. Event Database
A SQL-powered chatbot that answers questions about events stored in the database.

**Main features:**
- Classifies question types (general, budget, task, milestone, non-project)
- Generates and executes SQL queries based on user questions
- Provides natural language answers based on query results
- Asks for clarification when a question is unclear

![img.png](assets/database.png)

### 4. Utility Tools
Specialized tools for specific event planning tasks:

- **Budget categorizer**: Assigns budget categories to tasks
- **Dependency detector**: Identifies dependencies between tasks
- **Description generator**: Creates detailed task descriptions
- **Weekly reporter**: Generates progress reports for projects

## API endpoints

The service exposes these FastAPI endpoints:

| Method | Endpoint           | Description                                         |
|--------|--------------------|-----------------------------------------------------|
| GET    | `/healthcheck`     | Verifies system is operational                      |
| POST   | `/chat`            | General chat interface for event planning assistance|
| POST   | `/report`          | Generates reports based on project data             |
| POST   | `/try`             | Suggests event types and details                    |
| POST   | `/schedule`        | Creates detailed event schedules with tasks/budgets |
| POST   | `/description`     | Generates detailed task descriptions                |
| POST   | `/dependency`      | Identifies dependencies between tasks               |
| POST   | `/budget_category` | Categorizes tasks into budget categories            |


## Folder structure

```
planz-multi-agent/
  app.py                       # Main FastAPI application
  modules/
    routers/                   # API route definitions
      models.py                # Expected input format
      chat_router.py           # /chat and /report
      trial_router.py          # /try, /schedule, /description, /dependency, /budget_category
    services/
      common/                  # Shared helpers, including few-shot example merging
      chain/                   # Summary chains
      graphs/
        event_database/        # Database query agent
        event_schedule/        # Schedule planning agent
        event_suggestion/      # Event suggestion agent
      tools/
        budget_category/       # Budget categorization
        dependency/            # Task dependency detection
        task_description/      # Task description generation
        weekly_reporter.py     # Weekly report generation
  utils/                       # Config and settings
  requirements.txt             # Python dependencies
```

## Requirements

- Python 3.11+
- OpenAI API key
- MySQL database
- Dependencies listed in requirements.txt

## Environment variables

The following environment variables are required:
- `OPENAI_API_KEY`: Your OpenAI API key
- `PLANZ_HOST`: Database host
- `PLANZ_PORT`: Database port
- `PLANZ_USER`: Database username
- `PLANZ_DATABASE`: Database name
- `PLANZ_PASSWORD`: Database password

## Getting started

1. Clone the repository
2. Install dependencies with `pip install -r requirements.txt`
3. Set up environment variables in a `.env` file
4. Start the application:
   ```
   python app.py
   ```
   
Or use Docker:
```
docker build -t planz-multi-agent .
docker run -p 8000:8000 planz-multi-agent
```

## API examples

1. **Event Suggestion**:
   ```python
   response = client.post("/try", json={
       "conversation_id": "user123",
       "message": "Plan a baby shower to celebrate the upcoming birth of a baby, expected attendance of 20-40 guests. The event will take place at home on march 25, 2025 lasting a few hours"
   })
   ```

2. **Event Schedule Generation**:
   ```python
   response = client.post("/schedule", json={
       "conversation_id": "user123",
       "message":  "{\"What is the purpose of your event?\": \"Birthday party\", \"When do you need the event to be organized by?\": \"April 25, 2025\", \"Preferred time\": \"Evening\", \"Where would you like to hold the event?\": \"Outdoor venue\", \"What is the anticipated attendance? \": 20, \"What is your budget for the event?\": \"$500\", \"Do you have a theme or decor in mind?\": \"Classic white\", \"What kind of activities or entertainment are you planning?\": \"Live music\"}"
   })
   ```

3. **Event Database Queries**:
   ```python
   response = client.post("/chat", json={
       "conversation_id": "user123",
       "project_id": "1",
       "user_id": 66,
       "workspace_link": "https://testing.com/",
       "message": "Show me all tasks that are currently in progress"
   })
   ```

4. **Task Description Generation**:
   ```python
   response = client.post("/description", json={
       "table_before_event_day": "[\"Venue scouting and selection\", \"Finalize venue booking\"]",
       "table_on_the_event_day": "[\"Venue setup\", \"Vendor coordination\", \"Guest reception and assistance\"]",
       "table_after_the_event_day": "[\"Equipment return\", \"Event review\"]"
   })
   ```

5. **Budget Category Assignment**:
   ```python
   response = client.post("/budget_category", json={
       "message": ["Venue scouting and selection", "Live music booking", "Catering arrangement", "Decor and theme design", "Photography and videography"]
   })
   ```

6. **Task Dependency Detection**:
   ```python
   response = client.post("/dependency", json={
       "message": ["Venue scouting and selection", "Finalize venue booking", "Guest list preparation", "Catering arrangement", "Equipment rental", "Vendor confirmation"]
   })
   ```
   