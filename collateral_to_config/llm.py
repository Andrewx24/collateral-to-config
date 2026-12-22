"""Optional LLM provider interface, offline RuleBasedProvider, and FailoverProvider."""

from __future__ import annotations

import json
import logging
import os
import re
import time
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from dataclasses import dataclass
from typing import Any, Callable, Optional, Sequence, TypeVar

from pydantic import BaseModel, Field, ValidationError, field_validator

from collateral_to_config.schema import (
    CanonicalARField,
    DunningChannel,
    TemplateVariable,
    is_valid_email,
)

logger = logging.getLogger(__name__)

LLM_ACCEPT_CONFIDENCE = 0.8
_ModelT = TypeVar("_ModelT", bound=BaseModel)

_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


def _parse_json_object(raw_text: str) -> dict[str, Any]:
    """Parse a JSON object from an LLM text response, stripping markdown fences if needed."""
    text = raw_text.strip()
    fence = _CODE_FENCE_RE.search(text)
    if fence:
        text = fence.group(1).strip()
    elif not text.startswith("{"):
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            text = text[start : end + 1]

    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError(f"Expected JSON object from LLM provider, got {type(parsed).__name__}")
    return parsed


@dataclass
class ProviderCallRecord:
    """Telemetry recorded per provider call inside FailoverProvider."""

    provider: str
    task: str
    attempts: int
    latency_ms: float
    succeeded: bool
    error: Optional[str] = None


class Provider(ABC):
    """Minimal JSON-completion provider interface."""

    name: str = "provider"

    @abstractmethod
    def complete_json(self, task: str, text: str) -> Optional[dict[str, Any]]:
        """Return a JSON dict for *task* given *text*, or None to fall back to rules."""


class RuleBasedProvider(Provider):
    """Offline no-op provider that signals callers to use deterministic rules only."""

    name: str = "rule_based"

    def complete_json(self, task: str, text: str) -> Optional[dict[str, Any]]:
        return None


class AnthropicProvider(Provider):
    """Optional Anthropic Messages API JSON provider."""

    name: str = "anthropic"

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        timeout: float = 30.0,
        max_tokens: int = 1024,
    ) -> None:
        self.api_key = (api_key or os.environ.get("ANTHROPIC_API_KEY", "")).strip()
        self.model = (
            model
            or os.environ.get("ANTHROPIC_MODEL", "").strip()
            or "claude-sonnet-4-20250514"
        )
        self.timeout = timeout
        self.max_tokens = max_tokens

    def complete_json(self, task: str, text: str) -> Optional[dict[str, Any]]:
        if not self.api_key:
            return None
        try:
            import anthropic  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "The 'anthropic' package is required for AnthropicProvider. "
                "Install with: pip install 'collateral-to-config[llm]'"
            ) from exc

        client = anthropic.Anthropic(api_key=self.api_key, timeout=self.timeout)
        response = client.messages.create(
            model=self.model,
            max_tokens=self.max_tokens,
            temperature=0,
            system=(
                "You are a precise accounts-receivable onboarding extraction assistant. "
                "Return ONLY valid JSON with no prose or markdown commentary."
            ),
            messages=[
                {
                    "role": "user",
                    "content": f"Task: {task}\n\n{text}",
                }
            ],
        )
        chunks = [
            block.text
            for block in getattr(response, "content", [])
            if getattr(block, "type", "") == "text"
        ]
        return _parse_json_object("\n".join(chunks))


class OpenAIProvider(Provider):
    """Optional OpenAI Chat Completions JSON provider."""

    name: str = "openai"

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        timeout: float = 30.0,
        max_tokens: int = 1024,
    ) -> None:
        self.api_key = (api_key or os.environ.get("OPENAI_API_KEY", "")).strip()
        self.model = (
            model
            or os.environ.get("OPENAI_MODEL", "").strip()
            or "gpt-4o-mini"
        )
        self.timeout = timeout
        self.max_tokens = max_tokens

    def complete_json(self, task: str, text: str) -> Optional[dict[str, Any]]:
        if not self.api_key:
            return None
        try:
            import openai  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "The 'openai' package is required for OpenAIProvider. "
                "Install with: pip install 'collateral-to-config[llm]'"
            ) from exc

        client = openai.OpenAI(api_key=self.api_key, timeout=self.timeout)
        response = client.chat.completions.create(
            model=self.model,
            temperature=0,
            max_tokens=self.max_tokens,
            response_format={"type": "json_object"},
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are a precise accounts-receivable onboarding extraction assistant. "
                        "Return ONLY valid JSON."
                    ),
                },
                {
                    "role": "user",
                    "content": f"Task: {task}\n\n{text}",
                },
            ],
        )
        content = response.choices[0].message.content or "{}"
        return _parse_json_object(content)


class FailoverProvider(Provider):
    """Retries each provider with exponential backoff + timeout, then fails over to the next."""

    name: str = "failover"

    def __init__(
        self,
        providers: Sequence[Provider],
        max_retries: int = 2,
        base_delay: float = 0.5,
        timeout: float = 15.0,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.providers = list(providers)
        self.max_retries = max(0, max_retries)
        self.base_delay = max(0.0, base_delay)
        self.timeout = timeout
        self.sleep_fn = sleep_fn
        self.call_logs: list[ProviderCallRecord] = []

    def _call_with_timeout(
        self,
        provider: Provider,
        task: str,
        text: str,
    ) -> Optional[dict[str, Any]]:
        if self.timeout <= 0:
            return provider.complete_json(task, text)

        executor = ThreadPoolExecutor(max_workers=1)
        future = executor.submit(provider.complete_json, task, text)
        try:
            return future.result(timeout=self.timeout)
        except FuturesTimeoutError as exc:
            future.cancel()
            raise TimeoutError(
                f"Provider '{provider.name}' timed out after {self.timeout:.2f}s"
            ) from exc
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

    def complete_json(self, task: str, text: str) -> Optional[dict[str, Any]]:
        for provider in self.providers:
            if isinstance(provider, RuleBasedProvider):
                continue

            start = time.perf_counter()
            attempts = 0
            last_error: Optional[str] = None
            max_attempts = 1 + self.max_retries

            for attempt in range(max_attempts):
                attempts = attempt + 1
                try:
                    result = self._call_with_timeout(provider, task, text)
                except Exception as exc:
                    last_error = f"{type(exc).__name__}: {exc}"
                    if attempt < self.max_retries:
                        delay = self.base_delay * (2**attempt)
                        logger.warning(
                            "LLM attempt failed: provider=%s task=%s attempt=%d/%d error=%s retrying_in=%.2fs",
                            provider.name,
                            task,
                            attempts,
                            max_attempts,
                            last_error,
                            delay,
                        )
                        if delay > 0:
                            self.sleep_fn(delay)
                    continue

                latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
                if result is None:
                    # Clean decline (no result): move to next provider without retrying.
                    self.call_logs.append(
                        ProviderCallRecord(
                            provider=provider.name,
                            task=task,
                            attempts=attempts,
                            latency_ms=latency_ms,
                            succeeded=False,
                            error="returned None",
                        )
                    )
                    logger.info(
                        "LLM call declined: provider=%s task=%s attempts=%d latency_ms=%.2f",
                        provider.name,
                        task,
                        attempts,
                        latency_ms,
                    )
                    break

                if not isinstance(result, dict):
                    last_error = f"Expected dict response, got {type(result).__name__}"
                    if attempt < self.max_retries:
                        delay = self.base_delay * (2**attempt)
                        if delay > 0:
                            self.sleep_fn(delay)
                    continue

                self.call_logs.append(
                    ProviderCallRecord(
                        provider=provider.name,
                        task=task,
                        attempts=attempts,
                        latency_ms=latency_ms,
                        succeeded=True,
                    )
                )
                logger.info(
                    "LLM call succeeded: provider=%s task=%s attempts=%d latency_ms=%.2f",
                    provider.name,
                    task,
                    attempts,
                    latency_ms,
                )
                return result
            else:
                latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
                self.call_logs.append(
                    ProviderCallRecord(
                        provider=provider.name,
                        task=task,
                        attempts=attempts,
                        latency_ms=latency_ms,
                        succeeded=False,
                        error=last_error,
                    )
                )
                logger.warning(
                    "LLM provider exhausted: provider=%s task=%s attempts=%d latency_ms=%.2f error=%s",
                    provider.name,
                    task,
                    attempts,
                    latency_ms,
                    last_error,
                )

        return None


def default_provider() -> Provider:
    """Return RuleBasedProvider when no API keys are set; otherwise FailoverProvider."""
    anthropic_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()

    order = [
        item.strip().lower()
        for item in os.environ.get("LLM_PROVIDER_ORDER", "anthropic,openai").split(",")
        if item.strip()
    ]

    providers: list[Provider] = []
    for name in order:
        if name == "anthropic" and anthropic_key:
            providers.append(AnthropicProvider(api_key=anthropic_key))
        elif name == "openai" and openai_key:
            providers.append(OpenAIProvider(api_key=openai_key))

    if not providers:
        return RuleBasedProvider()

    return FailoverProvider(providers=providers)


class LLMHeaderMappingItem(BaseModel):
    """Single CSV header -> canonical AR field proposal from an LLM."""

    field: CanonicalARField
    column: str = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)
    source: str = Field(min_length=1)


class LLMHeaderMappingResponse(BaseModel):
    """Schema for LLM header-mapping fallback output."""

    mappings: list[LLMHeaderMappingItem] = Field(default_factory=list)


class LLMPlaceholderMappingItem(BaseModel):
    """Single unknown template placeholder -> canonical variable proposal from an LLM."""

    placeholder: str = Field(min_length=1)
    variable: TemplateVariable
    confidence: float = Field(ge=0.0, le=1.0)
    source: str = Field(min_length=1)


class LLMPlaceholderMappingResponse(BaseModel):
    """Schema for LLM template-placeholder fallback output."""

    mappings: list[LLMPlaceholderMappingItem] = Field(default_factory=list)


class LLMIntField(BaseModel):
    """Integer extraction with confidence and quoted source line."""

    value: int = Field(ge=0)
    confidence: float = Field(ge=0.0, le=1.0)
    source: str = Field(min_length=1)


class LLMEmailField(BaseModel):
    """Email extraction with format validation, confidence, and quoted source line."""

    value: str
    confidence: float = Field(ge=0.0, le=1.0)
    source: str = Field(min_length=1)

    @field_validator("value")
    @classmethod
    def check_email(cls, val: str) -> str:
        cleaned = val.strip()
        if not is_valid_email(cleaned):
            raise ValueError(f"Invalid email address from LLM: {val!r}")
        return cleaned


class LLMDunningStepItem(BaseModel):
    """Single dunning step extracted by an LLM with confidence and source line."""

    day_offset: int
    channel: DunningChannel
    template_id: Optional[str] = None
    note: Optional[str] = None
    confidence: float = Field(ge=0.0, le=1.0)
    source: str = Field(min_length=1)


class LLMPlaybookExtractionResponse(BaseModel):
    """Schema for LLM playbook fallback extraction."""

    payment_terms_days: Optional[LLMIntField] = None
    escalation_contact: Optional[LLMEmailField] = None
    dunning_steps: list[LLMDunningStepItem] = Field(default_factory=list)


def is_active_llm_provider(provider: Optional[Provider]) -> bool:
    """Return True if *provider* can make LLM calls (i.e. not None or RuleBasedProvider)."""
    return provider is not None and not isinstance(provider, RuleBasedProvider)


def complete_validated_json(
    provider: Optional[Provider],
    task: str,
    text: str,
    response_model: type[_ModelT],
) -> Optional[_ModelT]:
    """Call *provider* and validate against *response_model*; retry once with error feedback."""
    if not is_active_llm_provider(provider):
        return None
    assert provider is not None

    schema_json = json.dumps(response_model.model_json_schema(), indent=2)
    prompt = f"{text}\n\nReturn JSON matching this JSON Schema:\n{schema_json}"

    raw = provider.complete_json(task, prompt)
    if raw is None:
        return None

    try:
        return response_model.model_validate(raw)
    except ValidationError as exc:
        logger.warning(
            "LLM output failed schema validation for task=%s; retrying once: %s",
            task,
            exc,
        )
        retry_prompt = (
            f"{prompt}\n\n"
            f"Your previous JSON response failed validation with this error:\n{exc}\n"
            "Fix the errors and return valid JSON matching the schema."
        )
        raw_retry = provider.complete_json(task, retry_prompt)
        if raw_retry is None:
            return None
        try:
            return response_model.model_validate(raw_retry)
        except ValidationError as retry_exc:
            logger.warning(
                "LLM retry failed schema validation for task=%s; falling back to rules: %s",
                task,
                retry_exc,
            )
            return None

