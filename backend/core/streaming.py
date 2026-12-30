"""ASGI streaming primitives shared by the chat and replay endpoints."""

import json
from collections.abc import AsyncGenerator, Callable
from typing import Any

from anyio import CancelScope, Event, Lock, create_task_group, current_time, sleep
from fastapi.responses import StreamingResponse
from starlette.types import Message, Receive, Scope, Send

SSE_HEARTBEAT_SECONDS = 15.0
SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"}


def sse_frame(payload: dict[str, Any], *, event: str | None = None) -> str:
    """Encode a JSON payload using named or data-only SSE framing."""
    data = json.dumps(payload, default=str, ensure_ascii=False, allow_nan=False)
    if event is None:
        return f"data: {data}\n\n"
    return f"event: {event}\ndata: {data}\n\n"


class DisconnectAwareStreamingResponse(StreamingResponse):
    """Close the producer on disconnect and keep idle SSE connections alive."""

    def __init__(
        self,
        chunks: AsyncGenerator[str, None],
        *,
        media_type: str,
        stop: Callable[[], None] | None = None,
    ) -> None:
        headers = SSE_HEADERS if media_type == "text/event-stream" else None
        super().__init__(chunks, media_type=media_type, headers=headers)
        self._chunks = chunks
        self._stop = stop

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        started = Event()
        write_lock = Lock()
        last_write = 0.0
        finished = False

        async def send_frame(message: Message) -> None:
            nonlocal last_write, finished
            async with write_lock:
                await send(message)
                last_write = current_time()
                if message["type"] == "http.response.start":
                    started.set()
                elif not message.get("more_body", False):
                    finished = True

        try:
            async with create_task_group() as tasks:

                def stop_stream() -> None:
                    if self._stop is not None:
                        self._stop()
                    tasks.cancel_scope.cancel()

                async def cancel_on_disconnect() -> None:
                    await self.listen_for_disconnect(receive)
                    stop_stream()

                async def send_heartbeats() -> None:
                    nonlocal last_write
                    await started.wait()
                    while True:
                        await sleep(max(0.0, last_write + SSE_HEARTBEAT_SECONDS - current_time()))
                        async with write_lock:
                            if finished:
                                return
                            if current_time() - last_write < SSE_HEARTBEAT_SECONDS:
                                continue
                            try:
                                await send(
                                    {
                                        "type": "http.response.body",
                                        "body": b": heartbeat\n\n",
                                        "more_body": True,
                                    }
                                )
                            except OSError:
                                stop_stream()
                                return
                            last_write = current_time()

                tasks.start_soon(cancel_on_disconnect)
                if self.media_type == "text/event-stream":
                    tasks.start_soon(send_heartbeats)
                try:
                    await self.stream_response(send_frame)
                except OSError:
                    # The socket may close before the ASGI disconnect arrives.
                    pass
                finally:
                    stop_stream()
        finally:
            with CancelScope(shield=True):
                await self._chunks.aclose()
