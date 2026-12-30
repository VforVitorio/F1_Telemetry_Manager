"""
Chat API Endpoints

Handles chat requests from frontend and communicates with LM Studio.
Provides endpoints for health checks, sending messages, and streaming responses.
"""

import logging
import uuid
from collections.abc import AsyncGenerator
from contextlib import aclosing

from anyio import CancelScope
from fastapi import APIRouter, Depends, Header, HTTPException, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from starlette.concurrency import iterate_in_threadpool

from backend.core.config import STRATEGY_PROVIDER_GUIDANCE, ProviderConfigurationError, clamp_max_tokens
from backend.core.public_errors import INTERNAL_ERROR, PROVIDER_ERROR
from backend.core.rate_limit import rate_limit
from backend.core.streaming import DisconnectAwareStreamingResponse, sse_frame

from backend.services.chatbot import chat_engine
from backend.services.chatbot.llm_service import (
    check_health,
    get_available_models,
    normalize_json_floats,
    require_chat_provider,
    send_message as lm_send_message,
    stream_http_message as lm_stream_message,
    stream_message as lm_stream_plan_message,
    uses_chatgpt_plan,
    build_messages,
    LLMServiceError,
)
from backend.services.chatbot.stage_tracker import (
    clear_stage,
    get_stage,
)
from backend.models.chat_models import (
    ChatModelsResponse,
    ChatRequest,
    ChatResponse,
    ChatStageResponse,
    HealthResponse,
)
from backend.models.http_responses import public_errors, streaming_content
from backend.models.tool_schemas import ToolMessageRequest, ToolMessageResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/chat", tags=["chat"])


@router.get(
    "/health", operation_id="get_chat_health", response_model=HealthResponse,
    responses=public_errors(500),
)
def health_check():
    """
    Check if LM Studio is accessible and healthy.

    Returns:
        Health status information
    """
    try:
        health_info = check_health()
        return health_info
    except Exception as exc:
        logger.error("Chat health check failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=500, detail=INTERNAL_ERROR) from exc


@router.get(
    "/models", operation_id="get_chat_models", response_model=ChatModelsResponse,
    responses=public_errors(503, 500),
)
def get_models():
    """
    Get list of available models from LM Studio.

    Returns:
        List of model names
    """
    try:
        models = get_available_models()
        return {"models": models}
    except ProviderConfigurationError as exc:
        raise HTTPException(status_code=503, detail=STRATEGY_PROVIDER_GUIDANCE) from exc
    except LLMServiceError as exc:
        logger.error("Provider model discovery failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail=PROVIDER_ERROR) from exc
    except Exception as exc:
        logger.error("Chat model listing failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=500, detail=INTERNAL_ERROR) from exc


@router.post(
    "/message",
    operation_id="send_chat_message",
    response_model=ChatResponse,
    responses=public_errors(429, 503, 500),
    dependencies=[Depends(rate_limit("chat-message", capacity=10, per_minute=20))],
)
def send_chat_message(request: ChatRequest):
    """
    Send a message to LM Studio and get the complete response (non-streaming).

    Args:
        request: Chat request with message, history, and parameters

    Returns:
        Complete chat response
    """
    messages = None
    try:
        # Build messages array with multimodal support for vision models
        messages = build_messages(
            user_message=request.text,
            image_base64=request.image,
            chat_history=request.chat_history,
            context=request.context,
        )

        # Send to LM Studio (cost cap A3 #224: clamp the client budget server-side)
        response = lm_send_message(
            messages=messages,
            model=request.model,
            temperature=request.temperature,
            max_tokens=clamp_max_tokens(request.max_tokens),
            stream=False,
        )

        # Extract response content
        if "choices" in response and len(response["choices"]) > 0:
            content = response["choices"][0]["message"]["content"]
            llm_model = response.get("model")
            tokens_used = response.get("usage", {}).get("total_tokens")

            return ChatResponse(response=content, llm_model=llm_model, tokens_used=tokens_used)
        else:
            raise HTTPException(status_code=500, detail="Invalid response from LM Studio")

    except ProviderConfigurationError as exc:
        raise HTTPException(status_code=503, detail=STRATEGY_PROVIDER_GUIDANCE) from exc
    except LLMServiceError as exc:
        logger.error("Provider message failed (%s)", type(exc).__name__)

        # Always retry without image if an image was attached
        # Many vision errors don't have obvious keywords (e.g., "Channel Error")
        if request.image:
            logger.warning("Image request failed; retrying without image (%s)", type(exc).__name__)
            try:
                note = "\n\n[Note: Image was attached but the model couldn't process it]"
                if messages is None:
                    messages_text_only = build_messages(
                        user_message=request.text + note,
                        chat_history=request.chat_history,
                        context=request.context,
                    )
                else:
                    # Preserve the prepared summary, roles and typed tool evidence.
                    text = messages[-1]["content"][0]["text"]
                    messages_text_only = [*messages[:-1], {"role": "user", "content": text + note}]

                response = lm_send_message(
                    messages=messages_text_only,
                    model=request.model,
                    temperature=request.temperature,
                    max_tokens=clamp_max_tokens(request.max_tokens),
                    stream=False,
                )

                if "choices" in response and len(response["choices"]) > 0:
                    content = response["choices"][0]["message"]["content"]
                    return ChatResponse(
                        response=content
                        + "\n\n⚠️ Note: The attached image could not be processed. The model may not support vision, or the image format is incompatible.",
                        llm_model=response.get("model"),
                        tokens_used=response.get("usage", {}).get("total_tokens"),
                    )
            except Exception as retry_error:
                logger.error("Text-only provider retry failed (%s)", type(retry_error).__name__)
                raise HTTPException(status_code=503, detail=PROVIDER_ERROR)

        # No image attached, or retry failed
        raise HTTPException(status_code=503, detail=PROVIDER_ERROR) from exc
    except Exception as exc:
        logger.error("Chat message failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=500, detail=INTERNAL_ERROR) from exc


@router.post(
    "/stream",
    operation_id="stream_chat_message",
    response_class=StreamingResponse,
    responses=streaming_content("text/plain") | public_errors(429, 500),
    dependencies=[Depends(rate_limit("chat-stream", capacity=10, per_minute=20))],
)
def stream_chat_message(request: ChatRequest):
    """
    Send a message to LM Studio and stream the response.

    Args:
        request: Chat request with message, history, and parameters

    Returns:
        Streaming response with text chunks
    """
    try:
        # Build messages array with multimodal support for vision models
        messages = build_messages(
            user_message=request.text,
            image_base64=request.image,
            chat_history=request.chat_history,
            context=request.context,
        )

        async def generate() -> AsyncGenerator[str, None]:
            try:
                max_tokens = clamp_max_tokens(request.max_tokens)
                if uses_chatgpt_plan():
                    chunks = lm_stream_plan_message(
                        messages, request.model, request.temperature, max_tokens
                    )
                    try:
                        async for chunk in iterate_in_threadpool(chunks):
                            yield chunk
                    finally:
                        with CancelScope(shield=True):
                            await run_in_threadpool(chunks.close)
                else:
                    stream = lm_stream_message(
                        messages, request.model, request.temperature, max_tokens
                    )
                    async with aclosing(stream):
                        async for chunk in stream:
                            yield chunk
            except ProviderConfigurationError:
                yield f"\n\nError: {STRATEGY_PROVIDER_GUIDANCE}"
            except LLMServiceError as exc:
                logger.error("Provider stream failed (%s)", type(exc).__name__)
                yield f"\n\nError: {PROVIDER_ERROR}"
            except Exception as exc:
                logger.error("Chat stream failed (%s)", type(exc).__name__)
                yield f"\n\nError: {INTERNAL_ERROR}"

        return DisconnectAwareStreamingResponse(generate(), media_type="text/plain")

    except Exception as exc:
        logger.error("Chat stream initialization failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=500, detail=INTERNAL_ERROR) from exc


# ---------------------------------------------------------------------------
# /tool-message — Tool-aware chat (MCP-driven via chat_engine)
# ---------------------------------------------------------------------------
#
# Routing is now performed by the LLM itself: the chat_engine pulls every
# tool from the FastMCP server, exposes them via OpenAI's ``tools=`` API,
# and dispatches the model's choice back through the MCP client.  No more
# regex/keyword extractor, no more separate classifier — the model sees
# the same schemas an external MCP client would and decides for itself.
# The legacy ``tool_param_extractor``, ``query_classifier``, ``QueryRouter``
# and per-handler files were retired in the same refactor along with the
# ``/chat/query`` endpoint.


@router.get("/status", operation_id="get_chat_status", response_model=ChatStageResponse)
def chat_status(request_id: str):
    """Return the latest backend stage for *request_id* (smart-spinner poll target).

    The Streamlit chat polls this endpoint every ~1s while a message is in
    flight so the spinner label can mirror the real backend stage instead
    of rotating fake placeholders.
    """
    return {"stage": get_stage(request_id)}


@router.post(
    "/tool-message",
    operation_id="send_chat_tool_message",
    response_model=ToolMessageResponse,
    responses=public_errors(429, 503),
    dependencies=[Depends(rate_limit("chat-tool-message", capacity=10, per_minute=20))],
)
async def tool_message(
    request: ToolMessageRequest,
    response: Response,
    x_request_id: str | None = Header(default=None, alias="X-Request-Id"),
):
    """Tool-aware chat — non-streaming JSON variant.

    Drives ``chat_engine.get_response`` and packages the result into the
    ``ToolMessageResponse`` shape the rest of the API expects.  The
    optional ``X-Request-Id`` header is echoed into the stage tracker so
    the frontend's smart-spinner poll target (``/chat/status``) keeps
    working even for non-streaming consumers.
    """
    request_id = x_request_id or str(uuid.uuid4())
    try:
        result = await chat_engine.get_response(
            text=request.text,
            request_id=request_id,
            image=request.image,
            chat_history=request.chat_history,
            context=request.context,
            model=request.model,
            temperature=request.temperature,
            max_tokens=request.max_tokens,
        )
        if result.get("error"):
            logger.error("Tool chat provider failed")
            raise HTTPException(status_code=503, detail=PROVIDER_ERROR)
        if result.get("fallback"):
            response.headers["X-StratLab-Fallback"] = "1"
        return ToolMessageResponse(
            response=result.get("response") or "No response from LLM.",
            llm_model=result.get("llm_model"),
            tokens_used=result.get("tokens_used"),
            tool_result=result.get("tool_result"),
        )
    except ProviderConfigurationError as exc:
        raise HTTPException(status_code=503, detail=STRATEGY_PROVIDER_GUIDANCE) from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Tool chat request failed (%s)", type(exc).__name__)
        response.headers["X-StratLab-Fallback"] = "1"
        return ToolMessageResponse(response=PROVIDER_ERROR)
    finally:
        clear_stage(request_id)


@router.post(
    "/tool-message-stream",
    operation_id="stream_chat_tool_message",
    response_class=StreamingResponse,
    responses=streaming_content("text/event-stream") | public_errors(429, 503, 500),
    dependencies=[Depends(rate_limit("chat-tool-stream", capacity=10, per_minute=20))],
)
async def tool_message_stream(
    request: ToolMessageRequest,
    x_request_id: str | None = Header(default=None, alias="X-Request-Id"),
):
    """Tool-aware chat — Server-Sent Events streaming variant.

    Yields the same event sequence the frontend has consumed since v1.3:
    ``stage`` (whenever the backend phase advances), ``tool_result`` (rich
    structured payload that maps to the chat's tool renderers), ``token``
    (LLM text chunks for the live-typing UX), and ``done`` (final marker
    with provider metadata or an error). Idle streams send SSE comments
    every 15 seconds. The ``chat_engine`` produces (event, payload) tuples.
    """
    try:
        require_chat_provider()
    except ProviderConfigurationError as exc:
        raise HTTPException(status_code=503, detail=STRATEGY_PROVIDER_GUIDANCE) from exc

    request_id = x_request_id or str(uuid.uuid4())

    async def event_stream() -> AsyncGenerator[str, None]:
        try:
            events = chat_engine.stream_response(
                text=request.text,
                request_id=request_id,
                image=request.image,
                chat_history=request.chat_history,
                context=request.context,
                model=request.model,
                temperature=request.temperature,
                max_tokens=request.max_tokens,
                stream_tokens=request.stream_tokens,
            )
            async with aclosing(events):
                async for event_name, payload in events:
                    yield _sse(event_name, payload)
        except ProviderConfigurationError:
            message = STRATEGY_PROVIDER_GUIDANCE
            yield _sse("token", {"token": message})
            yield _sse("done", {"error": message})
        except Exception as exc:
            logger.error("Tool chat stream failed (%s)", type(exc).__name__)
            yield _sse("token", {"token": f"\n\nError: {INTERNAL_ERROR}"})
            yield _sse("done", {"error": INTERNAL_ERROR})
        finally:
            clear_stage(request_id)

    return DisconnectAwareStreamingResponse(event_stream(), media_type="text/event-stream")


def _sse(event: str, payload: dict) -> str:
    """Format a single Server-Sent Event frame.

    SSE allows a ``data:`` field to span multiple lines, but ``json.dumps``
    yields a single-line representation by default which keeps both the
    parser and the network frame simple.  ``ensure_ascii=False`` preserves
    accented characters — chat messages are bilingual.
    """
    return sse_frame(normalize_json_floats(payload), event=event)
