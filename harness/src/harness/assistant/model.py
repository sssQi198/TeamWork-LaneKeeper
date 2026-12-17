"""Chat Completions client, retries, and token accounting.

The Agents SDK defaults to the OpenAI Responses API. This module never uses
that default. It builds ``OpenAIChatCompletionsModel`` with the resolved base
URL (DeepSeek defaults and ``/v1`` cleanup included). The API key is read only
while constructing that client.

Tracing is disabled so the key is not exported to OpenAI's trace backend.
Provider retries are turned off. A 429 or 5xx is retried here, with a sleep
the tests can replace, at most three times.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from agents import (
    Model,
    ModelResponse,
    ModelRetrySettings,
    ModelSettings,
    ModelTracing,
    OpenAIChatCompletionsModel,
    set_tracing_disabled,
)
from agents.items import ItemHelpers, TResponseInputItem
from openai import AsyncOpenAI

from harness.assistant.limits import (
    MAX_MODEL_RETRIES,
    RETRY_BACKOFF_BASE_SECONDS,
    RETRY_BACKOFF_FACTOR,
)
from harness.config import Settings, resolve_llm
from harness.services.usage import read_budget, record_usage
from harness.timeutil import Clock

# Do this at import time. A later run must not start an exporter that phones home.
set_tracing_disabled(True)

RetrySleep = Callable[[float], Awaitable[None]]
NO_SDK_RETRY = ModelSettings(retry=ModelRetrySettings(max_retries=0))


class QuotaExceeded(Exception):
    """Today's token total already reached the limit. The model was not called."""

    def __init__(self) -> None:
        super().__init__("quota")


class AssistantModelError(Exception):
    """A model call failed. ``code`` is safe to log. The provider text is dropped."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def build_chat_model(settings: Settings) -> OpenAIChatCompletionsModel:
    """Build a Chat Completions model. This is the only place the key is read.

    ``base_url`` is the resolved endpoint, not the raw setting. A DeepSeek URL
    that ends in ``/v1`` or extra slashes is normalized first. The host is not
    rewritten.
    """
    endpoint = resolve_llm(settings)
    client = AsyncOpenAI(
        api_key=settings.llm_api_key.get_secret_value(),
        base_url=endpoint.base_url,
        max_retries=0,
    )
    return OpenAIChatCompletionsModel(model=endpoint.model, openai_client=client)


async def close_chat_model(model: object) -> None:
    """Close the client created by ``build_chat_model``. Ignore a second close."""
    client = getattr(model, "_client", None)
    close = getattr(client, "close", None)
    if close is None:
        return
    result = close()
    if isinstance(result, Awaitable):
        await result


def retry_delay(attempt: int) -> float:
    """Seconds to wait before retry number ``attempt`` (0 is the first retry)."""
    return RETRY_BACKOFF_BASE_SECONDS * (RETRY_BACKOFF_FACTOR**attempt)


def status_code_of(error: BaseException) -> int | None:
    """Walk the exception chain for an HTTP status. Do not read the body."""
    current: BaseException | None = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        code = _status_on(current)
        if code is not None:
            return code
        nxt = current.__cause__ or current.__context__
        current = nxt if isinstance(nxt, BaseException) else None
    return None


def response_text(response: ModelResponse) -> str:
    """Join text parts. Tool calls contribute nothing."""
    parts: list[str] = []
    for item in response.output:
        text = ItemHelpers.extract_text(item)
        if text:
            parts.append(text)
    return "\n".join(parts).strip()


class UsageKind:
    """Mutable so one metered model can bill a summary and then a reply."""

    def __init__(self, kind: str) -> None:
        self.kind = kind


class MeteredModel(Model):
    """Count tokens, stop at the daily limit, and retry 429 and 5xx."""

    def __init__(
        self,
        inner: Model,
        *,
        settings: Settings,
        clock: Clock,
        group_id: str,
        kind: UsageKind,
        sleep: RetrySleep | None = None,
    ) -> None:
        self._inner = inner
        self._settings = settings
        self._clock = clock
        self._group_id = group_id
        self._kind = kind
        self._sleep = sleep or _default_sleep

    async def get_response(
        self,
        system_instructions: str | None,
        input: str | list[TResponseInputItem],
        model_settings: ModelSettings,
        tools: list[Any],
        output_schema: Any,
        handoffs: list[Any],
        tracing: ModelTracing,
        *,
        previous_response_id: str | None,
        conversation_id: str | None,
        prompt: Any,
    ) -> ModelResponse:
        budget = await _to_thread(
            read_budget,
            self._settings.data_dir,
            self._group_id,
            self._settings,
            self._clock,
        )
        if not budget.allowed:
            raise QuotaExceeded()

        async def once() -> ModelResponse:
            return await self._inner.get_response(
                system_instructions,
                input,
                model_settings,
                tools,
                output_schema,
                handoffs,
                tracing,
                previous_response_id=previous_response_id,
                conversation_id=conversation_id,
                prompt=prompt,
            )

        response = await self._call_with_retry(once)
        usage = response.usage
        await _to_thread(
            record_usage,
            self._settings.data_dir,
            self._clock,
            group_id=self._group_id,
            kind=self._kind.kind,
            model=resolve_llm(self._settings).model,
            prompt_tokens=usage.input_tokens,
            completion_tokens=usage.output_tokens,
        )
        return response

    def set_usage_kind(self, kind: str) -> str:
        """Label the next calls. Returns the previous label so it can be restored."""
        if not isinstance(kind, str) or not kind.strip():
            raise ValueError("usage kind is required")
        previous = self._kind.kind
        self._kind.kind = kind
        return previous

    async def stream_response(
        self,
        system_instructions: str | None,
        input: str | list[TResponseInputItem],
        model_settings: ModelSettings,
        tools: list[Any],
        output_schema: Any,
        handoffs: list[Any],
        tracing: ModelTracing,
        *,
        previous_response_id: str | None,
        conversation_id: str | None,
        prompt: Any,
    ) -> AsyncIterator[Any]:
        """Streaming would skip the token log. Runs use ``get_response``."""
        del (
            system_instructions,
            input,
            model_settings,
            tools,
            output_schema,
            handoffs,
            tracing,
            previous_response_id,
            conversation_id,
            prompt,
        )
        raise AssistantModelError("streaming_disabled")
        yield  # pragma: no cover - keeps this an async generator for the ABC

    async def _call_with_retry(
        self,
        call: Callable[[], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        """Call ``call`` again after a 429 or 5xx. Other failures are not retried.

        The replacement error has no cause, so a provider body cannot leak through
        ``__cause__`` into a log line.
        """
        attempt = 0
        while True:
            try:
                return await call()
            except (QuotaExceeded, AssistantModelError):
                raise
            except Exception as exc:
                code = status_code_of(exc)
                if not _retryable(code) or attempt >= MAX_MODEL_RETRIES:
                    raise AssistantModelError(_error_code(code)) from None
                await self._sleep(retry_delay(attempt))
                attempt += 1


def _retryable(code: int | None) -> bool:
    return code == 429 or (code is not None and 500 <= code <= 599)


def _error_code(code: int | None) -> str:
    if code is None:
        return "model_error"
    return f"http_{code}"


def _status_on(error: BaseException) -> int | None:
    code = getattr(error, "status_code", None)
    if isinstance(code, int):
        return code
    response = getattr(error, "response", None)
    code = getattr(response, "status_code", None)
    if isinstance(code, int):
        return code
    return None


async def _default_sleep(seconds: float) -> None:
    import asyncio

    if seconds > 0:
        await asyncio.sleep(seconds)


async def _to_thread(func: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
    import asyncio

    return await asyncio.to_thread(func, *args, **kwargs)

