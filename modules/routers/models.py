from typing import Union
from pydantic import BaseModel, Field

from modules.services.limits import MAX_ID_CHARS, MAX_MESSAGE_CHARS, MAX_PAYLOAD_CHARS, MAX_URL_CHARS

# Every text field has a size limit (PLANZ_MAX_MESSAGE_CHARS, PLANZ_MAX_PAYLOAD_CHARS): a request that is
# too long is refused with 422 before any model sees it. Field(...) keeps a field required, as it was.


class TrialRequest(BaseModel):
    conversation_id: Union[None, str] = Field(..., max_length=MAX_ID_CHARS)
    # /try sends a short brief, /schedule a JSON document; /try checks the shorter limit itself.
    message: str = Field(..., max_length=MAX_PAYLOAD_CHARS)


class OneTimeRequest(BaseModel):
    message: str = Field(..., max_length=MAX_PAYLOAD_CHARS)  # a JSON array of tasks


class ScheduleRequest(BaseModel):
    table_before_event_day: str = Field(..., max_length=MAX_PAYLOAD_CHARS)
    table_on_the_event_day: str = Field(..., max_length=MAX_PAYLOAD_CHARS)
    table_after_the_event_day: str = Field(..., max_length=MAX_PAYLOAD_CHARS)


class ChatChoice(BaseModel):
    """One of the options the previous answer offered: its options.id and the item's key."""
    id: str = Field(..., min_length=1, max_length=MAX_ID_CHARS)
    key: str = Field(..., min_length=1, max_length=8)


class ChatRequest(BaseModel):
    conversation_id: Union[None, str] = Field(..., max_length=MAX_ID_CHARS)
    project_id: Union[None, str] = Field(..., max_length=MAX_ID_CHARS)
    user_id: Union[None, int]
    workspace_link: Union[None, str] = Field(..., max_length=MAX_URL_CHARS)
    message: Union[None, str] = Field(..., max_length=MAX_MESSAGE_CHARS)
    # Both optional, so a client that knows nothing about options keeps working unchanged.
    choice: Union[None, ChatChoice] = None
    accept_options: bool = False   # the client draws options as buttons; the answer text then has no list


class ReportRequest(BaseModel):
    # Digits only: the weekly report puts this id into its SQL text.
    project_id: Union[None, str] = Field(..., max_length=MAX_ID_CHARS, pattern=r"^\s*\d+\s*$")
