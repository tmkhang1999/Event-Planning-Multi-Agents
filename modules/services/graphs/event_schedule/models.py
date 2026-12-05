from typing import Dict, List, Any, TypedDict
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class ScheduleUpdate(BaseModel):
    operation: Literal["update", "insert", "delete"] = Field(
        description="update changes a task row, insert adds a task row, delete removes a task row.")
    table: Literal["before_event_day", "on_event_day", "after_event_day"] = Field(
        description="The table needed to update")
    row_index: int = Field(
        description="Index shown in [brackets] next to each row. 0 is the header and the Total row is computed in "
                    "code, so never target either. Use -1 with insert to add a task at the end.")
    new_values: List[str] = Field(
        default_factory=list,
        description="The row values ['Task', 'Effort', 'Deadline', 'Cost']; leave empty for delete.")


class ScheduleUpdateList(BaseModel):
    updates: List[ScheduleUpdate] = Field(description="List of schedule updates.")


# Define base models
class EventBudget(BaseModel):
    new_budget: str | None = Field(
        description="Advice only: your estimate when the user's budget looks unrealistic, else None. "
                    "It never replaces the user's budget.")
    estimate_low: float | None = Field(
        None, description="Your rough minimum total cost for this event as described (guests, place, type), as a "
                          "plain number in the budget's currency, e.g. 6000. Give it even when the budget looks fine; "
                          "null only when you cannot estimate.")
    original_budget: str = Field(description="The original budget for the event")
    currency: str = Field(description="The currency of the budget, such as USD, VND, etc.")


class EventSummary(BaseModel):
    category: str = Field(description="The most suitable category for this event.")
    command: str = Field(description="A summary command for the event planner, including any budget suggestions.")


class ScheduleTables(BaseModel):
    # gpt-5.4-nano wrote effort as 12 instead of "12"; one int failed the whole plan. Cells are text here.
    @field_validator("before_event_day", "on_event_day", "after_event_day", mode="before")
    @classmethod
    def _cells_as_text(cls, table):
        if not isinstance(table, list):
            return table
        return [[("" if c is None else str(c)) for c in row] if isinstance(row, list) else row for row in table]

    before_event_day: List[List[str]] = Field(
        default_factory=lambda: [["Stages", "Effort (hours)", "Duration", "Cost"], ["Total", "0", "0", "0"]])
    on_event_day: List[List[str]] = Field(
        default_factory=lambda: [["Stages", "Effort (hours)", "Duration", "Cost"], ["Total", "0", "0", "0"]])
    after_event_day: List[List[str]] = Field(
        default_factory=lambda: [["Stages", "Effort (hours)", "Duration", "Cost"], ["Total", "0", "0", "0"]])


# Define the state structure
class ScheduleState(TypedDict):
    conversation_id: str | None
    event_details: Dict[str, Any]
    category: str
    command: str
    currency: str
    original_budget: str
    new_budget: str | None
    estimate_low: float | None
    budget_check: Dict[str, Any] | None
    budget_fit: Dict[str, Any] | None
    schedule_check: Dict[str, Any] | None
    date_info: Dict[str, Any] | None
    edit_problems: List[str] | None
    before_event_day: List[List[str]]
    on_event_day: List[List[str]]
    after_event_day: List[List[str]]
    additional_info: str | None
    parsed_table_updates: List[ScheduleUpdate] | None