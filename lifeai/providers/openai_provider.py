"""OpenAI-backed AIProvider. Requires the `openai` package and an API key.

The key is read from the OPENAI_API_KEY environment variable only -- never
pass it as a CLI argument or paste it into a chat session with any
assistant. Set it in your own terminal before running `lifeai chat`:

    $env:OPENAI_API_KEY = "sk-..."   # current PowerShell session only
    setx OPENAI_API_KEY "sk-..."     # persists for future sessions

Model is configurable via OPENAI_MODEL (default below); OpenAI's model
lineup changes over time, so check your account's current model list
rather than assuming the default here is still current/optimal.
"""

from __future__ import annotations

import json
import os
from typing import Any

from ..ai_provider import AssistantTurn, ToolCall
from .provider_pool import register_rate_limit_type

DEFAULT_MODEL = "gpt-4o-mini"


class OpenAIProviderError(RuntimeError):
    """Raised when the OpenAI provider is misconfigured or a call fails."""


class OpenAIRateLimitError(OpenAIProviderError):
    """Raised on rate-limit or quota exhaustion so the pool can fall back."""


register_rate_limit_type(OpenAIRateLimitError)


def _prepare_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Translate chat.py's internal-only "image_data" key into OpenAI's
    actual vision format (a content *list* of text/image_url parts,
    instead of a plain string) -- the OpenAI SDK validates message shape
    client-side and would reject an unrecognized "image_data" field
    outright if passed straight through.
    """
    prepared: list[dict[str, Any]] = []
    for msg in messages:
        image = msg.get("image_data")
        if not image:
            prepared.append(msg)
            continue
        new_msg = {k: v for k, v in msg.items() if k != "image_data"}
        new_msg["content"] = [
            {"type": "text", "text": msg.get("content") or ""},
            {
                "type": "image_url",
                "image_url": {"url": f"data:{image['mime_type']};base64,{image['base64']}"},
            },
        ]
        prepared.append(new_msg)
    return prepared


class OpenAIProvider:
    def __init__(self, *, api_key: str | None = None, model: str | None = None) -> None:
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise OpenAIProviderError(
                "the 'openai' package is not installed; run `pip install openai`"
            ) from exc
        key = api_key or os.environ.get("OPENAI_API_KEY")
        if not key:
            raise OpenAIProviderError(
                "OPENAI_API_KEY is not set; set it as an environment variable "
                "in your own terminal (never paste it into a chat session)"
            )
        self._client = OpenAI(api_key=key)
        self.model = model or os.environ.get("OPENAI_MODEL", DEFAULT_MODEL)

    def get_completion(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> AssistantTurn:
        try:
            from openai import RateLimitError as _OpenAIRateLimitError
        except ImportError:
            _OpenAIRateLimitError = None  # type: ignore[assignment,misc]
        try:
            response = self._client.chat.completions.create(
                model=self.model,
                messages=_prepare_messages(messages),
                tools=tools,
                tool_choice="auto",
            )
        except Exception as exc:
            if _OpenAIRateLimitError and isinstance(exc, _OpenAIRateLimitError):
                raise OpenAIRateLimitError(str(exc)) from exc
            raise
        message = response.choices[0].message
        tool_calls = []
        for call in message.tool_calls or []:
            try:
                arguments = json.loads(call.function.arguments or "{}")
            except json.JSONDecodeError:
                arguments = {}
            tool_calls.append(ToolCall(id=call.id, name=call.function.name, arguments=arguments))
        return AssistantTurn(content=message.content, tool_calls=tool_calls)
