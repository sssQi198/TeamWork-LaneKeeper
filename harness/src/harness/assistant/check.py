"""``python -m harness check-llm``.

Saved ``runtime_config`` is applied first, then DeepSeek defaults. Missing
settings are named and the process exits non-zero without calling the model.
A complete configuration makes one small tool-using call. The key is never
printed.
"""

from __future__ import annotations

import asyncio
import sys

from agents import Agent, Model, RunConfig, Runner, function_tool

from harness.assistant.model import NO_SDK_RETRY, build_chat_model, status_code_of
from harness.config import LlmEndpoint, Settings, resolve_llm
from harness.errors import DatabaseError
from harness.services.llm_config import load_saved

_BASE_URL_LABEL = "HARNESS_LLM_BASE_URL（接口地址）"
_API_KEY_LABEL = "HARNESS_LLM_API_KEY（密钥）"
_MODEL_LABEL = "HARNESS_LLM_MODEL（模型名）"


def check_llm(settings: Settings, *, model: Model | None = None) -> int:
    """Return 0 when a tool call succeeds. Explain what is missing otherwise.

    Order: saved ``runtime_config``, then DeepSeek defaults from
    ``resolve_llm``, then the gap check. No network call is made while a
    required value is still missing.
    """
    try:
        load_saved(settings)
    except DatabaseError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    endpoint = resolve_llm(settings)
    missing = _missing_labels(settings, endpoint)
    if missing:
        print("模型还没有配置完整，缺少：", file=sys.stderr)
        for label in missing:
            print(f"- {label}", file=sys.stderr)
        return 1
    try:
        called = asyncio.run(_probe(settings, model))
    except Exception as exc:
        _print_failure(status_code_of(exc))
        return 1
    if not called:
        print("模型没有发起工具调用。请确认这个模型支持工具调用。", file=sys.stderr)
        return 1
    print("模型接口可用。")
    print(f"接口地址：{endpoint.base_url}")
    print(f"模型：{endpoint.model}")
    print("工具调用：已确认")
    return 0


def _missing_labels(settings: Settings, endpoint: LlmEndpoint) -> list[str]:
    missing: list[str] = []
    if not endpoint.base_url:
        missing.append(_BASE_URL_LABEL)
    if not settings.llm_api_key.get_secret_value():
        missing.append(_API_KEY_LABEL)
    if not endpoint.model:
        missing.append(_MODEL_LABEL)
    return missing


async def _probe(settings: Settings, model: Model | None) -> bool:
    used = model if model is not None else build_chat_model(settings)
    flag = {"called": False}

    async def ping() -> str:
        """Return pong so the check can see that a tool ran."""
        flag["called"] = True
        return "pong"

    tool = function_tool(ping, name_override="ping", strict_mode=True)
    agent = Agent(
        name="check",
        instructions=(
            "Call the ping tool once. After it returns, reply with ok. "
            "Do not answer before calling the tool."
        ),
        model=used,
        tools=[tool],
        model_settings=NO_SDK_RETRY,
    )
    try:
        await Runner.run(
            agent,
            "请调用 ping。",
            max_turns=2,
            run_config=RunConfig(tracing_disabled=True, trace_include_sensitive_data=False),
        )
    finally:
        if model is None:
            from harness.assistant.model import close_chat_model

            await close_chat_model(used)
    return bool(flag["called"])


def _print_failure(status_code: int | None) -> None:
    if status_code is None:
        print("模型调用失败。请检查接口地址、密钥和模型名。", file=sys.stderr)
        return
    print(
        f"模型调用失败（HTTP {status_code}）。请检查接口地址、密钥和模型名。",
        file=sys.stderr,
    )
