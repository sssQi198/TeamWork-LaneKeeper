"""A model that returns a script of text or tool calls. Tests never touch the network."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from typing import Any

from agents import ModelResponse, Usage
from agents.models.interface import Model
from openai.types.responses import (
    ResponseFunctionToolCall,
    ResponseOutputMessage,
    ResponseOutputText,
)


@dataclass
class Step:
    """One model turn. ``error`` is raised instead of returning a response."""

    text: str | None = None
    tool_name: str | None = None
    arguments: dict[str, Any] | None = None
    error: BaseException | None = None
    prompt_tokens: int = 3
    completion_tokens: int = 2
    release: threading.Event | None = None


@dataclass
class RecordedCall:
    instructions: str | None
    input_text: str
    tool_names: list[str] = field(default_factory=list)


class ScriptedModel(Model):
    """Pop ``steps`` in order. Optional ``notify_at`` fires once that many calls overlap."""

    def __init__(self, steps: list[Step] | None = None, *, notify_at: int | None = None) -> None:
        self.steps = list(steps or [])
        self.notify_at = notify_at
        self.calls: list[RecordedCall] = []
        self.reached = threading.Event()
        self._lock = threading.Lock()
        self._active = 0
        self._max_active = 0
        self._ids = 0

    @property
    def max_active(self) -> int:
        with self._lock:
            return self._max_active

    @property
    def active(self) -> int:
        with self._lock:
            return self._active

    async def get_response(
        self,
        system_instructions: str | None,
        input: str | list[Any],
        model_settings: Any,
        tools: list[Any],
        output_schema: Any,
        handoffs: list[Any],
        tracing: Any,
        *,
        previous_response_id: str | None,
        conversation_id: str | None,
        prompt: Any,
    ) -> ModelResponse:
        del model_settings, output_schema, handoffs, tracing
        del previous_response_id, conversation_id, prompt
        step = self._begin(system_instructions, input, tools)
        try:
            if step.release is not None:
                import asyncio

                await asyncio.to_thread(step.release.wait)
            if step.error is not None:
                raise step.error
            return self._response(step)
        finally:
            with self._lock:
                self._active -= 1

    async def stream_response(self, *_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("streaming is not used")

    def _begin(
        self,
        instructions: str | None,
        model_input: str | list[Any],
        tools: list[Any],
    ) -> Step:
        names = [tool.name for tool in tools if isinstance(getattr(tool, "name", None), str)]
        with self._lock:
            if not self.steps:
                raise RuntimeError("scripted model ran out of steps")
            step = self.steps.pop(0)
            self._active += 1
            self._max_active = max(self._max_active, self._active)
            self.calls.append(
                RecordedCall(
                    instructions=instructions,
                    input_text=_as_text(model_input),
                    tool_names=names,
                )
            )
            if self.notify_at is not None and self._active >= self.notify_at:
                self.reached.set()
        return step

    def _response(self, step: Step) -> ModelResponse:
        with self._lock:
            self._ids += 1
            number = self._ids
        if step.tool_name is not None:
            output = ResponseFunctionToolCall(
                type="function_call",
                call_id=f"call_{number}",
                name=step.tool_name,
                arguments=json.dumps(step.arguments or {}, ensure_ascii=False),
                status="completed",
            )
        else:
            output = ResponseOutputMessage(
                id=f"msg_{number}",
                type="message",
                role="assistant",
                status="completed",
                content=[
                    ResponseOutputText(
                        type="output_text",
                        text=step.text or "",
                        annotations=[],
                    )
                ],
            )
        prompt_tokens = step.prompt_tokens
        completion_tokens = step.completion_tokens
        return ModelResponse(
            output=[output],
            usage=Usage(
                requests=1,
                input_tokens=prompt_tokens,
                output_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens,
            ),
            response_id=None,
        )


def _as_text(value: object) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)
