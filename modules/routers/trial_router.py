import json
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, Any

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse

from modules.routers.models import TrialRequest, OneTimeRequest, ScheduleRequest
from modules.services import auth, limits
from modules.services.chain.trial_chain import TrialConversationChain
from modules.services.graphs.event_schedule.event_planner import PlanNotFoundError

# Constants
MAX_ATTEMPTS = 3

# Router and Chain initialization. The planner endpoints carry no project or user id, so a valid token is
# all that is asked of them (PLANZ_AUTH_MODE; off by default). Every route calls a model, so every route
# counts against the caller's rate limit.
trial_router = APIRouter(dependencies=[Depends(auth.token_claims), Depends(limits.rate_limited)])
trial_chain = TrialConversationChain()

# Configure logging
logger = logging.getLogger(__name__)


def parse_json_response(response: str) -> tuple[Dict[str, Any] | None, bool]:
    """
    Attempt to parse a JSON response string.

    Args:
        response: JSON string to parse

    Returns:
        Tuple of (parsed_json, success_flag)
    """
    try:
        return json.loads(response), True
    except json.JSONDecodeError:
        logger.warning("Failed to decode JSON response")
        return None, False


def handle_response(response: str, conversation_id: str, intake: dict | None = None) -> JSONResponse:
    """
    Create a standardized JSON response.

    Args:
        response: Response string to process
        conversation_id: ID of the conversation

    Returns:
        Formatted JSONResponse object
    """
    response_dict, success = parse_json_response(response)
    content = {
        "conversation_id": conversation_id,
        "message": None if success else response,
        "data": response_dict if success else None
    }
    if intake is not None:
        # Computed in code: event type, filled / missing / unreadable details, assumptions, budget floor.
        content["intake"] = intake
    return JSONResponse(status_code=status.HTTP_200_OK, content=content)


# Routes are plain def, not async def: FastAPI runs them in its thread pool, so a slow model call does not
# stop other requests (or /healthcheck) while it waits.
@trial_router.post("/try")
def generate_trial_response(data: TrialRequest, claims=Depends(auth.token_claims)) -> JSONResponse:
    """Generate a trial response for the given message."""
    limits.check_length(data.message, "message")
    if data.conversation_id is None:
        logger.info("Generating new conversation ID")
        data.conversation_id = trial_chain.generate_id()

    # Pass the id so details from earlier turns are merged instead of forgotten. It is stored under the
    # token's user (auth.owner_key), so someone else's conversation id reads nothing; the client still gets
    # back the id it sent.
    result = trial_chain.suggest_event_with_intake(data.message, auth.owner_key(claims, data.conversation_id))
    return handle_response(result["response"], data.conversation_id, result["intake"])


@trial_router.post("/schedule")
def generate_schedule(data: TrialRequest, claims=Depends(auth.token_claims)) -> JSONResponse:
    """Generate a schedule based on event data."""
    if data.conversation_id is None:
        logger.info("Generating new conversation ID")
        data.conversation_id = trial_chain.generate_id()

    try:
        event_dict = json.loads(data.message)
    except json.JSONDecodeError:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to decode JSON message"
        )

    try:
        response = trial_chain.generate_schedule(auth.owner_key(claims, data.conversation_id), event_dict)
    except PlanNotFoundError:
        # Worded here, with the id the client sent: the error itself names the key the plan is stored under.
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail=f"No saved plan for conversation '{data.conversation_id}'. "
                                   "Generate a schedule before editing it.")
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content={
            "conversation_id": data.conversation_id,
            "data": response
        }
    )


@trial_router.post("/description")
def generate_description(data: ScheduleRequest) -> JSONResponse:
    """
    Process description generation tasks for different event stages concurrently.
    """
    # Validate and parse input JSON
    try:
        tables = {
            "table_before_event_day": json.loads(data.table_before_event_day),
            "table_on_the_event_day": json.loads(data.table_on_the_event_day),
            "table_after_the_event_day": json.loads(data.table_after_the_event_day)
        }
    except json.JSONDecodeError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid JSON format in one or more tables"
        )

    # Validate table contents
    for table_name, table_data in tables.items():
        if not isinstance(table_data, list):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"{table_name} must be a list of tasks"
            )
        for task in table_data:
            # A task is the key of its answer, so it must be text.
            if not isinstance(task, str) or not task.strip() or len(task) > limits.MAX_TITLE_CHARS:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"{table_name}: each task must be a non-empty text of at most "
                           f"{limits.MAX_TITLE_CHARS} characters"
                )

    # Each task is one model call: refuse a request that asks for too many instead of running them all.
    total, most = sum(len(t) for t in tables.values()), limits.max_description_tasks()
    if total > most:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"{total} tasks in one request; at most {most} are accepted. Send them in smaller groups."
        )

    # Process tasks concurrently
    results = {table_name: {} for table_name in tables.keys()}

    with ThreadPoolExecutor(max_workers=limits.DESCRIPTION_WORKERS) as executor:
        futures = {}
        for table_name, table_data in tables.items():
            for task in table_data:
                future = executor.submit(trial_chain.generate_description, task)
                futures[future] = (table_name, task)

        for future in as_completed(futures):
            table_name, task = futures[future]
            results[table_name][task] = future.result()

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content={"data": results}
    )


@trial_router.post("/dependency")
def generate_dependency(data: OneTimeRequest) -> JSONResponse:
    """Generate dependency relationships between tasks."""
    try:
        tasks = json.loads(data.message)
        if not isinstance(tasks, list) or not tasks:
            raise ValueError("Invalid task list")
    except (json.JSONDecodeError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Message must be a non-empty JSON array of tasks"
        )

    for attempt in range(MAX_ATTEMPTS):
        response = trial_chain.detect_dependency(data.message)
        response_dict, success = parse_json_response(response)

        if success:
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content={"data": response_dict}
            )

        logger.warning(f"Attempt {attempt + 1} failed to generate dependencies")

    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Failed to generate dependencies after multiple attempts"
    )


@trial_router.post("/budget_category")
def generate_budget_category(data: OneTimeRequest) -> JSONResponse:
    """Categorize tasks into budget categories."""
    try:
        tasks = json.loads(data.message)
        if not isinstance(tasks, list) or not tasks:
            raise ValueError("Invalid task list")
    except (json.JSONDecodeError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Message must be a non-empty JSON array of tasks"
        )

    for attempt in range(MAX_ATTEMPTS):
        response = trial_chain.categorize_budget(data.message)
        response_dict, success = parse_json_response(response)

        if success:
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content={"data": response_dict}
            )

        logger.warning(f"Attempt {attempt + 1} failed to categorize budget")

    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Failed to categorize budget after multiple attempts"
    )