from fastapi import APIRouter
from fastapi.responses import JSONResponse

from ..schemas import ChatHistoryClearResponse, ChatHistoryResponse, ChatMessage, ChatRequest
from ..services import get_conversation_log, get_trigger_service, handle_chat_request
from ..services.conversation.event_queue import get_event_queue

router = APIRouter(prefix="/chat", tags=["chat"])


@router.post("/send", response_class=JSONResponse, summary="Submit a chat message and receive a completion")
# Handle incoming chat messages and route them to the interaction agent
async def chat_send(
    payload: ChatRequest,
) -> JSONResponse:
    return await handle_chat_request(payload)


@router.get("/history", response_model=ChatHistoryResponse)
# Retrieve the conversation history from the log
def chat_history() -> ChatHistoryResponse:
    messages = get_conversation_log().to_chat_messages()
    # A message is logged when its turn starts. While the event queue holds it, show it anyway.
    messages += [
        ChatMessage(role="user", content=event.text)
        for event in get_event_queue().pending()
        if event.kind == "user" and not event.recorded
    ]
    return ChatHistoryResponse(messages=messages)


@router.post("/typing", status_code=204, summary="The user is writing; hold the next reply briefly")
# Carries no text: only that keys are being pressed
async def chat_typing() -> None:
    get_event_queue().note_typing()


@router.delete("/history", response_model=ChatHistoryClearResponse)
def clear_history() -> ChatHistoryClearResponse:
    from ..services import get_agent_directory, get_execution_agent_log_store

    # Clear conversation log
    log = get_conversation_log()
    log.clear()

    # Clear execution agent logs
    execution_logs = get_execution_agent_log_store()
    execution_logs.clear()

    # Clear the agent directory
    get_agent_directory().clear()

    # Clear stored triggers
    trigger_service = get_trigger_service()
    trigger_service.clear()

    # Clear what the activity feed reads beyond the logs above: the LLM trace and
    # prompts, and the mock Gmail audit (its mail stays).
    from ..openrouter_client.metering import METER

    METER.clear_files()
    from ..config import get_settings

    if get_settings().gmail_is_mock:
        from ..services.mock_gmail import get_mock_gmail

        get_mock_gmail().clear_audit()

    return ChatHistoryClearResponse()


__all__ = ["router"]
