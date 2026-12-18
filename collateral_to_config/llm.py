"""LLM providers.

`RuleBasedProvider` is the offline default. `AnthropicProvider` and
`OpenAIProvider` run only when their API keys are set. `FailoverProvider`
retries one provider with exponential backoff, then moves to the next.
Each call logs provider, latency, and attempt count. Model names come from
`ANTHROPIC_MODEL` and `OPENAI_MODEL`.
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.request
from typing import Protocol

logger = logging.getLogger("collateral_to_config.llm")


class ProviderError(Exception):
    """A provider call failed. Failover retries these."""


class Provider(Protocol):
    name: str

    def complete(self, prompt: str) -> str | None:
        """Return model text, or None when this provider has nothing to add."""


class RuleBasedProvider:
    """Offline provider. `complete` does not touch the network."""

    name = "rule_based"

    def complete(self, prompt: str) -> str | None:
        return None


def _log_call(provider: str, latency_ms: float, attempt: int, ok: bool) -> None:
    logger.info(
        json.dumps(
            {
                "event": "llm_call",
                "provider": provider,
                "latency_ms": round(latency_ms, 1),
                "attempt": attempt,
                "ok": ok,
            }
        )
    )


class AnthropicProvider:
    name = "anthropic"

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        timeout: float = 30.0,
        base_url: str = "https://api.anthropic.com",
    ) -> None:
        self.api_key = api_key if api_key is not None else os.environ.get("ANTHROPIC_API_KEY", "")
        self.model = model or os.environ.get("ANTHROPIC_MODEL") or "claude-sonnet-4-5"
        self.timeout = timeout
        self.base_url = base_url.rstrip("/")

    def complete(self, prompt: str) -> str:
        if not self.api_key:
            raise ProviderError("ANTHROPIC_API_KEY is not set")
        body = json.dumps(
            {
                "model": self.model,
                "max_tokens": 2000,
                "messages": [{"role": "user", "content": prompt}],
            }
        ).encode()
        request = urllib.request.Request(
            f"{self.base_url}/v1/messages",
            data=body,
            headers={
                "content-type": "application/json",
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode())
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise ProviderError(str(exc)) from exc
        try:
            return str(payload["content"][0]["text"])
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError("anthropic response had no text") from exc


class OpenAIProvider:
    name = "openai"

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        timeout: float = 30.0,
        base_url: str = "https://api.openai.com",
    ) -> None:
        self.api_key = api_key if api_key is not None else os.environ.get("OPENAI_API_KEY", "")
        self.model = model or os.environ.get("OPENAI_MODEL") or "gpt-4o-mini"
        self.timeout = timeout
        self.base_url = base_url.rstrip("/")

    def complete(self, prompt: str) -> str:
        if not self.api_key:
            raise ProviderError("OPENAI_API_KEY is not set")
        body = json.dumps(
            {
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
            }
        ).encode()
        request = urllib.request.Request(
            f"{self.base_url}/v1/chat/completions",
            data=body,
            headers={
                "content-type": "application/json",
                "authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode())
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise ProviderError(str(exc)) from exc
        try:
            return str(payload["choices"][0]["message"]["content"])
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError("openai response had no text") from exc


class FailoverProvider:
    """Try each provider up to `max_attempts`, then move on. All failed -> None."""

    name = "failover"

    def __init__(
        self,
        providers: list[Provider],
        max_attempts: int = 3,
        base_delay: float = 0.5,
        sleep=time.sleep,
    ) -> None:
        self.providers = list(providers)
        self.max_attempts = max_attempts
        self.base_delay = base_delay
        self.sleep = sleep

    def complete(self, prompt: str) -> str | None:
        for provider in self.providers:
            for attempt in range(1, self.max_attempts + 1):
                started = time.perf_counter()
                try:
                    result = provider.complete(prompt)
                except Exception:
                    _log_call(provider.name, _elapsed_ms(started), attempt, False)
                    if attempt < self.max_attempts:
                        self.sleep(self.base_delay * (2 ** (attempt - 1)))
                    continue
                ok = bool(result)
                _log_call(provider.name, _elapsed_ms(started), attempt, ok)
                if ok:
                    return result
                if attempt < self.max_attempts:
                    self.sleep(self.base_delay * (2 ** (attempt - 1)))
        return None


def default_provider() -> Provider:
    """Real models only when an API key is present. Otherwise the offline provider."""

    chain: list[Provider] = []
    if os.environ.get("ANTHROPIC_API_KEY"):
        chain.append(AnthropicProvider())
    if os.environ.get("OPENAI_API_KEY"):
        chain.append(OpenAIProvider())
    if not chain:
        return RuleBasedProvider()
    return FailoverProvider(chain)


def _elapsed_ms(started: float) -> float:
    return (time.perf_counter() - started) * 1000
