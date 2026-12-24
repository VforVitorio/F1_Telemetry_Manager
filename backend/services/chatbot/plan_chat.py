"""Adapt Telemetry chat messages to the native host's plan transport."""

from __future__ import annotations

import base64
import logging
import os
from collections.abc import Callable, Generator
from contextvars import copy_context
from dataclasses import dataclass, field, replace
from queue import SimpleQueue
from threading import Event, Thread
from typing import TYPE_CHECKING, Any

from backend.core.public_errors import PROVIDER_ERROR
from backend.services.chatbot.llm_service import LLMServiceError

if TYPE_CHECKING:
    from src.f1_strat_manager.plan_selection import PlanSelection
    from src.f1_strat_manager.plan_transport import PlanResult

logger = logging.getLogger(__name__)
SETUP_REQUIRED = "Select a ChatGPT account and model in the local launcher."
_IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}


@dataclass
class PlanChatTurn:
    """Keep the request's account and specialist settings across all its calls."""

    specialist: PlanSelection
    chat: PlanSelection
    cancelled: Event = field(default_factory=Event)

    @classmethod
    def open(cls) -> PlanChatTurn:
        """Resolve local selection and apply overrides to chat calls only."""
        try:
            from src.f1_strat_manager import plan_selection

            specialist = plan_selection.require_plan_selection()
            chat = replace(
                specialist,
                model=os.getenv("F1_CHATGPT_CHAT_MODEL", specialist.model),
                effort=os.getenv("F1_CHATGPT_CHAT_EFFORT", specialist.effort),
            )
        except Exception as exc:
            logger.warning("ChatGPT plan setup unavailable (%s)", type(exc).__name__)
            raise LLMServiceError(SETUP_REQUIRED) from None
        return cls(specialist, chat)

    def run(
        self,
        instructions: str,
        items: list[dict],
        tools: list[dict] | None = None,
        on_text: Callable[[str], None] | None = None,
    ) -> PlanResult:
        """Send a single Responses request with cooperative cancellation."""
        try:
            from src.f1_strat_manager import plan_transport

            return plan_transport.run_plan_response(
                self.chat,
                instructions=instructions,
                input_items=items,
                tools=tools,
                is_cancelled=self.cancelled.is_set,
                on_text=on_text,
            )
        except Exception as exc:
            if not self.cancelled.is_set():
                logger.warning("ChatGPT plan request failed (%s)", type(exc).__name__)
            raise LLMServiceError(PROVIDER_ERROR) from None

    def send(self, messages: list[dict], tools: list[dict] | None = None) -> dict:
        """Return the response shape consumed by the existing JSON routes."""
        instructions, items = prepare_request(messages)
        result = self.run(instructions, items, tools)
        message: dict[str, Any] = {"content": result.text}
        if result.calls:
            message["tool_calls"] = [
                {
                    "id": call.call_id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": call.arguments},
                }
                for call in result.calls
            ]
        return {"choices": [{"message": message}], "model": self.chat.model}

    def stream(
        self, instructions: str, items: list[dict]
    ) -> Generator[str | PlanResult, None, None]:
        """Bridge provisional text followed by a validated terminal result."""
        events: SimpleQueue[str | PlanResult | LLMServiceError] = SimpleQueue()

        def produce() -> None:
            try:
                events.put(self.run(instructions, items, on_text=events.put))
            except LLMServiceError as exc:
                events.put(exc)

        # Preserve the wrapper's request context in the transport thread.
        context = copy_context()
        Thread(target=context.run, args=(produce,), daemon=True).start()
        completed = False
        try:
            deltas = []
            while True:
                event = events.get()
                if isinstance(event, LLMServiceError):
                    raise event
                if isinstance(event, str):
                    if event:
                        deltas.append(event)
                        yield event
                    continue
                emitted = "".join(deltas)
                if not event.text.startswith(emitted):
                    raise LLMServiceError(PROVIDER_ERROR)
                completed = True
                if remainder := event.text[len(emitted) :]:
                    yield remainder
                yield event
                return
        finally:
            if not completed:
                self.cancelled.set()


def prepare_request(messages: list[dict]) -> tuple[str, list[dict]]:
    """Separate trusted instructions from history and the current user input."""
    instructions = []
    items = []
    for message in messages:
        role = message["role"]
        content = message["content"]
        if role == "system":
            instructions.append(content)
        elif role == "user" and isinstance(content, list):
            items.append({"role": role, "content": [_input_part(part) for part in content]})
        elif role in ("user", "assistant") and isinstance(content, str):
            items.append({"role": role, "content": content})
        else:
            raise LLMServiceError(PROVIDER_ERROR)
    return "\n\n".join(instructions), items


def _input_part(part: dict) -> dict:
    if part["type"] == "text":
        return {"type": "input_text", "text": part["text"]}
    if part["type"] == "image_url":
        url = part["image_url"]["url"]
        metadata, separator, encoded = url.partition(",")
        if separator and metadata.startswith("data:") and metadata.endswith(";base64"):
            mime_type = metadata.removeprefix("data:").removesuffix(";base64")
            try:
                if mime_type in _IMAGE_TYPES and base64.b64decode(encoded, validate=True):
                    return {"type": "input_image", "image_url": url, "detail": "auto"}
            except ValueError:
                pass
    raise LLMServiceError(PROVIDER_ERROR)


def responses_tools(tools: list[dict]) -> list[dict]:
    """Keep optional MCP arguments optional in Responses function definitions."""
    return [
        {
            "type": "function",
            **tool["function"],
            "parameters": {
                "type": "object",
                **tool["function"]["parameters"],
                "additionalProperties": False,
            },
            "strict": False,
        }
        for tool in tools
    ]
