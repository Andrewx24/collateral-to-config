import json
import logging
import urllib.request

import pytest

from collateral_to_config.llm import (
    AnthropicProvider,
    FailoverProvider,
    OpenAIProvider,
    ProviderError,
    RuleBasedProvider,
    default_provider,
)


class Scripted:
    def __init__(self, name: str, results: list) -> None:
        self.name = name
        self.results = list(results)
        self.calls = 0

    def complete(self, prompt: str):
        self.calls += 1
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def test_failover_succeeds_after_two_failures(caplog):
    provider = Scripted("primary", [ProviderError("no"), ProviderError("no"), "ok"])
    sleeps: list[float] = []
    failover = FailoverProvider([provider], max_attempts=3, base_delay=0.5, sleep=sleeps.append)
    with caplog.at_level(logging.INFO, logger="collateral_to_config.llm"):
        assert failover.complete("prompt") == "ok"
    assert provider.calls == 3
    assert sleeps == [0.5, 1.0]
    payloads = [json.loads(record.message) for record in caplog.records]
    assert payloads[-1]["provider"] == "primary"
    assert payloads[-1]["attempt"] == 3
    assert payloads[-1]["ok"] is True
    assert "latency_ms" in payloads[-1]


def test_failover_moves_to_the_next_provider():
    first = Scripted("primary", [ProviderError("down"), ProviderError("down")])
    second = Scripted("backup", ["answer"])
    failover = FailoverProvider([first, second], max_attempts=2, base_delay=0, sleep=lambda _seconds: None)
    assert failover.complete("prompt") == "answer"
    assert first.calls == 2
    assert second.calls == 1


def test_failover_returns_none_when_all_fail():
    first = Scripted("primary", [ProviderError("down")])
    second = Scripted("backup", [ProviderError("down")])
    failover = FailoverProvider([first, second], max_attempts=1, base_delay=0, sleep=lambda _seconds: None)
    assert failover.complete("prompt") is None


def test_timeout_is_passed_to_the_socket(monkeypatch):
    captured: dict = {}

    def fake_urlopen(request, timeout=None):
        captured["timeout"] = timeout
        captured["url"] = request.full_url
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    provider = AnthropicProvider(api_key="test-key", timeout=2.5, base_url="http://127.0.0.1:9")
    with pytest.raises(ProviderError):
        provider.complete("hello")
    assert captured["timeout"] == 2.5
    assert captured["url"].endswith("/v1/messages")

    openai = OpenAIProvider(api_key="test-key", timeout=1.5, base_url="http://127.0.0.1:9")
    with pytest.raises(ProviderError):
        openai.complete("hello")
    assert captured["timeout"] == 1.5


def test_model_names_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-test")
    monkeypatch.setenv("OPENAI_MODEL", "gpt-test")
    assert AnthropicProvider(api_key="k").model == "claude-test"
    assert OpenAIProvider(api_key="k").model == "gpt-test"


def test_no_network_without_api_keys(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    def boom(*_args, **_kwargs):
        raise AssertionError("network call")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    provider = default_provider()
    assert isinstance(provider, RuleBasedProvider)
    assert provider.complete("hello") is None
