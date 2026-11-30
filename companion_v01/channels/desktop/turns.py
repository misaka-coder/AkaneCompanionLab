"""Connect background desktop turns to the shared Agent and existing event relay."""
from __future__ import annotations

import asyncio
from contextlib import aclosing
from typing import Any
from companion_v01.agent.controls.cancellation import cancellation_requested
from companion_v01.routes.think_stream import iterate_turn_events
from .delivery.events import DesktopTurnEventRelay


async def process_background_desktop_turn(engine: Any, payload: dict[str, Any],
                                          relay: DesktopTurnEventRelay) -> dict[str, Any]:
    relay.suppress_text = relay.suppress_text or payload.get("plugin_text_delivery") == "single_message"
    streaming = getattr(engine, "process_turn_stream", None)
    if not callable(streaming) or (relay.deliver is None and callable(getattr(engine, "process_turn", None))):
        # Older embedded clients have no event transport; retain their existing
        # final-frame-only path. Production routers bind the relay explicitly.
        return await asyncio.to_thread(engine.process_turn, payload)
    await relay.start()
    frame = None
    try:
        async with aclosing(iterate_turn_events(lambda: streaming(payload))) as events:
            async for event in events:
                if event.get("type") in {"final", "final_ui"}:
                    frame = event.get("payload")
                    # Model completion and presentation revocation are separate
                    # facts. The delivery owner still checks the live scope.
                    continue
                if cancellation_requested():
                    frame = {"status": "stopped", "speech": ""}
                    break
                # Tool effects are delivered by the normal final frame, once,
                # rather than repeated through progress envelopes.
                await relay.emit(event)
        if isinstance(frame, dict) and frame.get("status") != "stopped" and not frame.get("_transient_final_failure"):
            return frame
        if cancellation_requested() or (isinstance(frame, dict) and frame.get("status") == "stopped"):
            await relay.end(stopped=True)
            return {"status": "stopped", "speech": ""}
        if not isinstance(frame, dict) or frame.get("_transient_final_failure"):
            raise RuntimeError("desktop_session_turn_incomplete")
        return frame
    except BaseException as exc:
        await relay.end(failed=not isinstance(exc, asyncio.CancelledError),
                        stopped=isinstance(exc, asyncio.CancelledError))
        raise
