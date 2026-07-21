"""Anthropic Claude-backed AIProvider.

Converts the OpenAI chat-completion message format (used as the canonical
in-memory format by the chat loop) to Anthropic's format on every call, so
the rest of the application never needs to know which backend is active.

Set ANTHROPIC_API_KEY in your environment before running. Never paste the
key into a chat session with any assistant:

    $env:ANTHROPIC_API_KEY = "sk-ant-..."   # current PowerShell session only
    setx ANTHROPIC_API_KEY "sk-ant-..."     # persists for future sessions

Model is configurable via ANTHROPIC_MODEL (default below).
"""

from __future__ import annotations

import json
import os
from typing import Any

from ..ai_provider import AssistantTurn, ToolCall
from .provider_pool import register_rate_limit_type

DEFAULT_MODEL = "claude-sonnet-4-6"


class ClaudeProviderError(RuntimeError):
    """Raised when the Claude provider is misconfigured or a call fails."""


class ClaudeRateLimitError(ClaudeProviderError):
    """Raised specifically on rate-limit or quota exhaustion so the pool can fall back."""


register_rate_limit_type(ClaudeRateLimitError)


def _to_anthropic_messages(messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """Convert OpenAI-format messages to Anthropic format.

    Returns (system_prompt, anthropic_messages). The system message is
    extracted and returned separately; all other roles are translated.
    Consecutive tool-result messages are batched into one user message with
    multiple tool_result content blocks, which is what Anthropic requires.
    """
    system = ""
    result: list[dict[str, Any]] = []

    for msg in messages:
        role = msg.get("role", "")

        if role == "system":
            system = msg.get("content") or ""
            continue

        if role == "user":
            text = msg.get("content") or ""
            blocks: list[dict[str, Any]] = [{"type": "text", "text": text}]
            image = msg.get("image_data")
            if image:
                blocks.append({
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": image["mime_type"],
                        "data": image["base64"],
                    },
                })
            result.append({"role": "user", "content": blocks})

        elif role == "assistant":
            blocks: list[dict[str, Any]] = []
            if msg.get("content"):
                blocks.append({"type": "text", "text": msg["content"]})
            for tc in msg.get("tool_calls") or []:
                raw_args = tc.get("function", {}).get("arguments") or "{}"
                try:
                    parsed = json.loads(raw_args)
                except json.JSONDecodeError:
                    parsed = {}
                blocks.append({
                    "type": "tool_use",
                    "id": tc["id"],
                    "name": tc["function"]["name"],
                    "input": parsed,
                })
            result.append({"role": "assistant", "content": blocks})

        elif role == "tool":
            tool_result: dict[str, Any] = {
                "type": "tool_result",
                "tool_use_id": msg.get("tool_call_id", ""),
                "content": msg.get("content") or "",
            }
            # Batch consecutive tool results into the same user message.
            if (
                result
                and result[-1]["role"] == "user"
                and isinstance(result[-1]["content"], list)
                and all(b.get("type") == "tool_result" for b in result[-1]["content"])
            ):
                result[-1]["content"].append(tool_result)
            else:
                result.append({"role": "user", "content": [tool_result]})

    return system, result


def _to_anthropic_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert OpenAI function-calling tool schema to Anthropic tool schema."""
    result = []
    for tool in tools:
        fn = tool.get("function", {})
        result.append({
            "name": fn["name"],
            "description": fn.get("description", ""),
            "input_schema": fn.get("parameters", {"type": "object", "properties": {}}),
        })
    return result


class ClaudeProvider:
    def __init__(self, *, api_key: str | None = None, model: str | None = None) -> None:
        try:
            import anthropic as _anthropic
            self._anthropic = _anthropic
        except ImportError as exc:
            raise ClaudeProviderError(
                "the 'anthropic' package is not installed; run `pip install anthropic`"
            ) from exc
        key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            raise ClaudeProviderError(
                "ANTHROPIC_API_KEY is not set; set it as an environment variable "
                "in your own terminal (never paste it into a chat session)"
            )
        self._client = _anthropic.Anthropic(api_key=key)
        self.model = model or os.environ.get("ANTHROPIC_MODEL", DEFAULT_MODEL)

    @property
    def label(self) -> str:
        return self.model

    def get_completion(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> AssistantTurn:
        system, anthropic_messages = _to_anthropic_messages(messages)
        anthropic_tools = _to_anthropic_tools(tools)
        try:
            response = self._client.messages.create(
                model=self.model,
                max_tokens=4096,
                system=system,
                messages=anthropic_messages,
                tools=anthropic_tools,
            )
        except self._anthropic.RateLimitError as exc:
            raise ClaudeRateLimitError(str(exc)) from exc
        except self._anthropic.APIStatusError as exc:
            if exc.status_code in (429, 529):
                raise ClaudeRateLimitError(str(exc)) from exc
            raise ClaudeProviderError(str(exc)) from exc

        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        for block in response.content:
            if block.type == "text":
                text_parts.append(block.text)
            elif block.type == "tool_use":
                tool_calls.append(ToolCall(
                    id=block.id,
                    name=block.name,
                    arguments=block.input if isinstance(block.input, dict) else {},
                ))

        content = " ".join(text_parts) if text_parts else None
        return AssistantTurn(content=content, tool_calls=tool_calls)
