from enum import Enum
from typing import Any, List, Optional

from pydantic import BaseModel, Field, field_validator
from typing_extensions import TypedDict


class Query(BaseModel):
    statement: str = Field(description="SQL query statement")
    reasoning: str = Field(description="Reasoning behind the query definition")
    is_valid: bool = Field(True, description="Indicates if the statement is syntactically valid")
    result: List[Any] = Field("", description="Query result")
    error: str = Field("", description="Error message if exists")

    @property
    def error_info(self) -> str:
        """Returns formatted error information."""
        return (
            f"Failed SQL query:\n{self.statement}\n\n"
            f"Reasoning:\n{self.reasoning}\n\n"
            f"Error: {self.error}"
        )

class QuestionType(Enum):
    GENERAL_REQUEST = "general_request"
    BUDGET_REQUEST = "budget_request"
    TASK_REQUEST = "task_request"
    MILESTONE_REQUEST = "milestone_request"
    NON_PROJECT = "non_project"


class ClassificationOutput(BaseModel):
    question_type: QuestionType
    requires_clarification: bool = Field(
        description="Indicates if the query is unclear and needs further clarification")
    suggested_clarification: str = Field(
        description="A suggested clarifying question if clarification is needed; otherwise, empty")
    answer: str = Field(
        description="A response to be used for non-project queries (e.g., greetings or capability inquiries). If not applicable, leave empty.")

    @field_validator('question_type', mode='before')
    @classmethod
    def normalize_question_type(cls, value):
        if isinstance(value, str):
            return value.lower()
        return value


class QueryResponse(BaseModel):
    """Structure for query generation response."""
    statement: str = Field(description="SQL query statement")
    reasoning: str = Field(description="Query design reasoning")


class SQLState(TypedDict):
    conversation_id: str
    original_question: str
    current_question: str
    project_id: int
    user_id: int
    workspace_link: str
    max_attempts: int
    attempts: int
    current_query: Optional[Query]
    error_message: Optional[str]
    tables_info: Optional[str]
    answer: str
    history_context: Optional[str]
    context_window: int
    requires_clarification: bool
    suggested_clarification: str
    question_type: Optional[QuestionType]
    values_checked: bool
    tool: Optional[str]
    tool_note: Optional[str]
    tool_matched: Optional[dict]
    tool_total: Optional[int]      # rows matching in all, when the builder's row cap cut the list
    tool_sums: Optional[dict]
    tool_facts: Optional[dict]     # figures of a two-spec answer, computed by code
    language: Optional[str]  # 'vi' / 'en' decided in code from the user's message, or None
    sql_context: Optional[str]  # what the SQL writer must know beyond the stand-alone question (chat flow)
    milestone_dates: Optional[dict]  # milestone title -> YYYY-MM-DD, for "until the wedding day" in SQL


class SchemaRelevance(BaseModel):
    """Structure for schema relevance results"""
    relevant_tables: List[str] = Field(description="List of relevant database tables")
    reasoning: str = Field(description="Reasoning for the relevance determination")
