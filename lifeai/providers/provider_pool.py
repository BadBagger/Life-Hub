"""Multi-provider pool with automatic fallback on rate limits.

Holds an ordered list of (label, provider) pairs. When a provider hits a
rate limit or quota error it falls back to the next one in the list and
retries transparently, printing a one-line notice so you always know which
model actually answered. Manual /switch cycles through providers on demand.
"""

from __future__ import annotations

from typing import Any

from ..ai_provider import AssistantTurn, AIProvider


class ProviderExhaustedError(RuntimeError):
    """Raised when every provider in the pool has failed on the same request."""


# Error types that signal a rate limit or quota problem (not a bug).
# Each provider module registers its own sentinel here.
_RATE_LIMIT_TYPES: tuple[type[Exception], ...] = ()


def register_rate_limit_type(exc_type: type[Exception]) -> None:
    global _RATE_LIMIT_TYPES
    _RATE_LIMIT_TYPES = (*_RATE_LIMIT_TYPES, exc_type)


class ProviderPool:
    """An ordered pool of providers with automatic rate-limit fallback."""

    def __init__(
        self,
        providers: list[tuple[str, AIProvider]],
        *,
        print_fn: Any = print,
    ) -> None:
        if not providers:
            raise ValueError("ProviderPool requires at least one provider")
        self._providers = providers
        self._index = 0
        self._print = print_fn

    @property
    def label(self) -> str:
        return self._providers[self._index][0]

    @property
    def count(self) -> int:
        return len(self._providers)

    def switch(self) -> str:
        """Manually advance to the next provider. Returns the new label."""
        self._index = (self._index + 1) % len(self._providers)
        return self.label

    def get_completion(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> AssistantTurn:
        tried = 0
        start = self._index
        while tried < len(self._providers):
            label, provider = self._providers[self._index]
            try:
                return provider.get_completion(messages, tools)
            except _RATE_LIMIT_TYPES as exc:  # type: ignore[misc]
                tried += 1
                next_index = (self._index + 1) % len(self._providers)
                if tried < len(self._providers):
                    next_label = self._providers[next_index][0]
                    self._print(
                        f"[{label} limit reached — switching to {next_label}]"
                    )
                    self._index = next_index
                else:
                    raise ProviderExhaustedError(
                        f"all {len(self._providers)} provider(s) hit a rate limit"
                    ) from exc
        raise ProviderExhaustedError("provider pool is empty")
