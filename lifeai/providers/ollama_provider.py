"""Local Ollama-backed AIProvider -- free, private, no API key or network call.

Uses the same qwen3:14b model HomeMind's own local evaluation adapter uses
(see homemind/ollama_eval.py and CLAUDE.md's APPROVED_RUNTIME_PROFILE), so
Life Hub's everyday fridge/cleaning/work chat doesn't need to spend OpenAI
API credits on requests a local model handles fine. Talks to Ollama's
/api/chat endpoint directly over HTTP -- Ollama must already be running
(`ollama serve`, or the Windows app) with the model pulled
(`ollama pull qwen3:14b`).
"""

from __future__ import annotations

import json
from typing import Any

from ..ai_provider import AssistantTurn, ToolCall
from .provider_pool import register_rate_limit_type

DEFAULT_MODEL = "qwen3:14b"
DEFAULT_ENDPOINT = "http://127.0.0.1:11434"
DEFAULT_NUM_CTX = 8192  # matches HomeMind's approved "homemind-windows-ollama-8k" profile
_AVAILABILITY_TIMEOUT = 3.0
_REQUEST_TIMEOUT = 120.0


class OllamaProviderError(RuntimeError):
    """Raised when the local Ollama provider is misconfigured or unreachable."""


class OllamaUnavailableError(OllamaProviderError):
    """Raised when a request to an already-verified Ollama server fails mid-conversation.

    Registered as a pool fallback trigger (like a rate-limit error) so a
    dropped local server during a live chat falls through to Claude/OpenAI
    instead of the whole conversation just failing.
    """


register_rate_limit_type(OllamaUnavailableError)


def _to_ollama_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fix up the one incompatibility between the chat loop's OpenAI-format
    history and what Ollama's /api/chat expects: OpenAI encodes each tool
    call's arguments as a JSON *string* (assistant.tool_calls[].function.
    arguments); Ollama's own strict JSON parser expects an *object* there
    (and returns arguments as an object itself -- see get_completion below).
    Sending the OpenAI string form back to Ollama on the second turn of a
    tool-calling round trip 400s with "Value looks like object, but can't
    find closing '}' symbol" -- verified live against qwen3:14b. Every other
    field (roles, tool_call_id, etc.) Ollama accepts as-is.
    """
    fixed: list[dict[str, Any]] = []
    for msg in messages:
        if msg.get("role") != "assistant" or not msg.get("tool_calls"):
            fixed.append(msg)
            continue
        new_msg = dict(msg)
        new_calls = []
        for call in msg["tool_calls"]:
            new_call = dict(call)
            function = dict(call.get("function", {}))
            args = function.get("arguments")
            if isinstance(args, str):
                try:
                    function["arguments"] = json.loads(args or "{}")
                except json.JSONDecodeError:
                    function["arguments"] = {}
            new_call["function"] = function
            new_calls.append(new_call)
        new_msg["tool_calls"] = new_calls
        fixed.append(new_msg)
    return fixed


class OllamaProvider:
    def __init__(
        self,
        *,
        model: str | None = None,
        endpoint: str | None = None,
        num_ctx: int | None = None,
    ) -> None:
        try:
            import requests  # noqa: F401
        except ImportError as exc:
            raise OllamaProviderError(
                "the 'requests' package is not installed; run `pip install requests`"
            ) from exc

        self.model = model or DEFAULT_MODEL
        self.endpoint = (endpoint or DEFAULT_ENDPOINT).rstrip("/")
        self.num_ctx = num_ctx or DEFAULT_NUM_CTX

        self._verify_available()

    def _verify_available(self) -> None:
        import requests

        try:
            resp = requests.get(f"{self.endpoint}/api/tags", timeout=_AVAILABILITY_TIMEOUT)
            resp.raise_for_status()
        except requests.RequestException as exc:
            raise OllamaProviderError(
                f"Ollama isn't reachable at {self.endpoint} "
                "(is it running? try `ollama serve` or open the Ollama app)"
            ) from exc

        names = {m.get("name", "") for m in resp.json().get("models", [])}
        # Ollama model names commonly include a ":tag" suffix (e.g. "qwen3:14b");
        # match on the full name first, then fall back to the bare name in case
        # a differently-tagged variant is installed.
        if self.model not in names and not any(
            n.split(":")[0] == self.model.split(":")[0] for n in names
        ):
            raise OllamaProviderError(
                f"model '{self.model}' is not pulled in Ollama "
                f"(run `ollama pull {self.model}`); installed: {sorted(names) or 'none'}"
            )

    def get_completion(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> AssistantTurn:
        import requests

        try:
            resp = requests.post(
                f"{self.endpoint}/api/chat",
                json={
                    "model": self.model,
                    "stream": False,
                    "think": False,  # ~3-4x faster; the chat loop doesn't use reasoning traces
                    "tools": tools,
                    "messages": _to_ollama_messages(messages),
                    "options": {"temperature": 0, "num_ctx": self.num_ctx},
                },
                timeout=_REQUEST_TIMEOUT,
            )
            resp.raise_for_status()
        except requests.RequestException as exc:
            raise OllamaUnavailableError(f"local Ollama request failed: {exc}") from exc

        message = resp.json().get("message", {})
        tool_calls: list[ToolCall] = []
        for i, call in enumerate(message.get("tool_calls") or []):
            function = call.get("function", {})
            # Ollama returns arguments as a parsed dict already (unlike OpenAI's
            # JSON-encoded string) -- tolerate a string too in case that changes.
            arguments = function.get("arguments", {})
            if isinstance(arguments, str):
                import json

                try:
                    arguments = json.loads(arguments or "{}")
                except json.JSONDecodeError:
                    arguments = {}
            tool_calls.append(
                ToolCall(
                    id=call.get("id") or f"call_{i}",
                    name=function.get("name", ""),
                    arguments=arguments,
                )
            )

        return AssistantTurn(content=message.get("content"), tool_calls=tool_calls)
