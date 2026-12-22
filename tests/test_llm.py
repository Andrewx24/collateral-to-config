"""Unit tests for LLM provider interface, retry, failover, timeout, and offline safety."""

from __future__ import annotations

import logging
import time
from typing import Any, Optional

import pytest

from collateral_to_config.llm import (
    AnthropicProvider,
    FailoverProvider,
    OpenAIProvider,
    Provider,
    RuleBasedProvider,
    default_provider,
)


class FakeProvider(Provider):
    """Configurable test provider for verifying retry, failover, and timeout."""

    def __init__(
        self,
        name: str,
        responses: list[Any],
        delay_seconds: float = 0.0,
    ) -> None:
        self.name = name
        self._responses = list(responses)
        self.delay_seconds = delay_seconds
        self.calls: list[tuple[str, str]] = []

    def complete_json(self, task: str, text: str) -> Optional[dict[str, Any]]:
        self.calls.append((task, text))
        if self.delay_seconds > 0:
            time.sleep(self.delay_seconds)
        if not self._responses:
            return None
        nxt = self._responses.pop(0)
        if isinstance(nxt, BaseException):
            raise nxt
        return nxt


def test_default_provider_is_rule_based_without_api_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    provider = default_provider()
    assert isinstance(provider, RuleBasedProvider)
    assert provider.complete_json("playbook", "some text") is None


def test_default_provider_builds_failover_when_keys_exist(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-anth-key")
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai-key")
    monkeypatch.delenv("LLM_PROVIDER_ORDER", raising=False)

    provider = default_provider()
    assert isinstance(provider, FailoverProvider)
    assert [type(p) for p in provider.providers] == [AnthropicProvider, OpenAIProvider]


def test_retry_with_exponential_backoff_succeeds_before_failover(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sleeps: list[float] = []
    primary = FakeProvider(
        "primary",
        [RuntimeError("rate limit"), RuntimeError("503"), {"ok": True}],
    )
    backup = FakeProvider("backup", [{"ok": "backup"}])

    failover = FailoverProvider(
        providers=[primary, backup],
        max_retries=2,
        base_delay=0.25,
        timeout=5.0,
        sleep_fn=sleeps.append,
    )

    with caplog.at_level(logging.INFO, logger="collateral_to_config.llm"):
        result = failover.complete_json("mapping", "headers")

    assert result == {"ok": True}
    assert len(primary.calls) == 3
    assert len(backup.calls) == 0
    assert sleeps == [0.25, 0.5]
    assert len(failover.call_logs) == 1
    assert failover.call_logs[0].provider == "primary"
    assert failover.call_logs[0].attempts == 3
    assert failover.call_logs[0].succeeded is True
    assert "provider=primary" in caplog.text
    assert "attempts=3" in caplog.text
    assert "latency_ms=" in caplog.text


def test_failover_order_when_primary_exhausts_retries() -> None:
    sleeps: list[float] = []
    primary = FakeProvider(
        "primary",
        [RuntimeError("down"), RuntimeError("down"), RuntimeError("down")],
    )
    secondary = FakeProvider("secondary", [{"field": "amount_due"}])

    failover = FailoverProvider(
        providers=[primary, secondary],
        max_retries=2,
        base_delay=0.1,
        timeout=5.0,
        sleep_fn=sleeps.append,
    )

    result = failover.complete_json("mapping", "headers")
    assert result == {"field": "amount_due"}
    assert len(primary.calls) == 3
    assert len(secondary.calls) == 1
    assert [log.provider for log in failover.call_logs] == ["primary", "secondary"]
    assert failover.call_logs[0].succeeded is False
    assert failover.call_logs[1].succeeded is True


def test_all_providers_fail_returns_none() -> None:
    p1 = FakeProvider("p1", [RuntimeError("err1"), RuntimeError("err2")])
    p2 = FakeProvider("p2", [RuntimeError("err3"), RuntimeError("err4")])

    failover = FailoverProvider(
        providers=[p1, p2],
        max_retries=1,
        base_delay=0.0,
        timeout=5.0,
        sleep_fn=lambda _: None,
    )

    assert failover.complete_json("playbook", "text") is None
    assert len(p1.calls) == 2
    assert len(p2.calls) == 2
    assert all(not log.succeeded for log in failover.call_logs)


def test_timeout_triggers_failover_to_next_provider() -> None:
    slow = FakeProvider("slow", [{"slow": True}], delay_seconds=0.5)
    fast = FakeProvider("fast", [{"fast": True}])

    failover = FailoverProvider(
        providers=[slow, fast],
        max_retries=0,
        base_delay=0.0,
        timeout=0.05,
        sleep_fn=lambda _: None,
    )

    result = failover.complete_json("templates", "body")
    assert result == {"fast": True}
    assert failover.call_logs[0].provider == "slow"
    assert failover.call_logs[0].succeeded is False
    assert "TimeoutError" in (failover.call_logs[0].error or "")
    assert failover.call_logs[1].provider == "fast"
    assert failover.call_logs[1].succeeded is True


def test_no_network_call_without_api_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    # Even if AnthropicProvider / OpenAIProvider are instantiated directly without keys,
    # they return None before importing SDKs or touching the network.
    assert AnthropicProvider().complete_json("playbook", "text") is None
    assert OpenAIProvider().complete_json("playbook", "text") is None
