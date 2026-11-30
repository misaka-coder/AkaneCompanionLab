"""Plain assistant output adapter for the common generation/retry pipeline."""
from services import provider_continuation as continuation

from ...model_runtime.contracts import ChatJSONResult
from ...tools.protocol.invocation import NATIVE_REASONING_CONTENT_FIELD, NATIVE_TOOL_CALLS_FIELD

TEXT_RETRY_NOTE = (
    "The preceding response was empty or incomplete. Continue the task using "
    "native tools or give your complete answer as ordinary text."
)


def call_text_result(client, kwargs):
    arguments = {key: value for key, value in kwargs.items() if key != "fallback"}
    result = client.call_chat_agent_result(**arguments)
    parsed = {"speech": result.text}
    if result.native_tool_calls:
        parsed[NATIVE_TOOL_CALLS_FIELD] = result.native_tool_calls
        if result.reasoning_content:
            parsed[NATIVE_REASONING_CONTENT_FIELD] = result.reasoning_content
        if result.continuation:
            parsed[continuation.RESULT_FIELD] = result.continuation
    return ChatJSONResult(parsed=parsed, raw_text=result.raw_text or result.text,
        error=result.error, failure=result.failure, fallback_used=result.truncated,
        finish_reason=result.finish_reason, native_finish_reason=result.native_finish_reason,
        request_attempts=result.request_attempts,
        provider_continuation=result.continuation if not result.native_tool_calls else {})
