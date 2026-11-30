"""Host concurrency limit and model-facing batching rule."""

import config


def tool_parallel_limit() -> int:
    return config.TOOL_MAX_PARALLEL


def tool_parallel_prompt() -> str:
    return (
        "[TOOL BATCHING]\n"
        "You MUST submit all currently needed, independent native tool calls with known arguments together in one response, "
        "including multiple calls to the SAME tool. Each call carries its own arguments: for example, read several known "
        "files or edit different non-conflicting files in multiple calls within that response. "
        "Do not split them across rounds. Wait only for a real dependency or resource conflict. "
        "Never invent work or guess arguments to fill a batch."
    )
