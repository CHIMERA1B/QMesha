"""
QMesha LLM Client — Provider-agnostic chat completion layer.

This module is the single point through which QMesha talks to language models.
Centralizing it here keeps provider-specific quirks (reasoning parameters, token
budget semantics, structured-output syntax) out of the agent and tool code.

The client speaks the OpenAI Chat Completions schema, which is implemented by
OpenAI directly and by most compatible gateways, including self-hosted routers
such as LiteLLM, vLLM, and Ollama. Point ``QMESHA_LLM_BASE_URL`` at any
compatible endpoint to change providers without touching QMesha's code.

Design notes
------------
* **Availability is explicit.** ``LLMClient.available`` reports whether a usable
  credential exists. Callers are expected to check it and degrade deliberately
  rather than discovering a missing key through an exception at run time.
* **Structured output is first class.** Agent reasoning needs machine-readable
  verdicts, not prose to be regex-parsed. ``complete_json`` enforces a JSON
  schema and validates the result before returning it.
* **Failures are typed.** ``LLMError`` distinguishes a genuine model or transport
  failure from a missing configuration, so callers can treat them differently.
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass
from typing import Any

import structlog

from qmesha.config import settings

logger = structlog.get_logger(__name__)

# Model families differ in how they accept a visible-output token cap and how
# they are asked to reason. Mapping this once here avoids scattering provider
# conditionals through the rest of the codebase.
_GPT_PREFIXES = ("gpt-", "o1", "o3", "o4")
_CLAUDE_PREFIXES = ("claude-",)
_GEMINI_PREFIXES = ("gemini-",)


class LLMError(RuntimeError):
    """Raised when a language model call fails after exhausting retries."""


class LLMUnavailableError(LLMError):
    """Raised when no usable model credential is configured."""


@dataclass(frozen=True)
class LLMUsage:
    """Token accounting for a single completion, used for cost attribution."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    _total_tokens: int | None = None

    @property
    def total_tokens(self) -> int:
        """
        Total tokens billed.

        Providers that report a total directly are trusted over the sum of the
        parts, because some bill reasoning tokens that appear in neither the
        prompt nor the completion count.
        """
        if self._total_tokens is not None:
            return self._total_tokens
        return self.prompt_tokens + self.completion_tokens


# Accepted alias: `TokenUsage` reads more naturally at call sites that only care
# about counting tokens, and both names refer to the same structure.
TokenUsage = LLMUsage


def _strip_code_fence(text: str) -> str:
    """
    Remove a Markdown code fence wrapping a JSON payload, if present.

    Models occasionally fence structured output even when a schema was supplied.
    The payload inside is valid, so rejecting the response over formatting the
    caller never requested would be needlessly brittle.
    """
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped
    lines = stripped.splitlines()
    if len(lines) < 2:
        return stripped
    # Drop the opening fence, which may carry a language hint such as ```json.
    body = lines[1:]
    if body and body[-1].strip().startswith("```"):
        body = body[:-1]
    return "\n".join(body).strip()


@dataclass(frozen=True)
class LLMResponse:
    """A model completion together with the metadata needed to audit it."""

    content: str
    model: str
    usage: LLMUsage
    finish_reason: str = "stop"

    @property
    def truncated(self) -> bool:
        """
        Whether the model stopped because it hit the token cap.

        Worth checking before trusting a long answer: a truncated response is
        often syntactically valid but semantically incomplete.
        """
        return self.finish_reason == "length"

    def json(self) -> Any:
        """Parse the response body as JSON, raising ``LLMError`` if malformed."""
        payload = _strip_code_fence(self.content)
        try:
            return json.loads(payload)
        except json.JSONDecodeError as exc:
            raise LLMError(
                f"Model response was not valid JSON: {exc}. Received: {self.content[:200]!r}"
            ) from exc


def _family_of(model: str) -> str:
    """Classify a model identifier into a provider family."""
    lowered = model.lower()
    if lowered.startswith(_CLAUDE_PREFIXES):
        return "claude"
    if lowered.startswith(_GEMINI_PREFIXES):
        return "gemini"
    if lowered.startswith(_GPT_PREFIXES):
        return "gpt"
    return "unknown"


class LLMClient:
    """
    Asynchronous client for OpenAI-compatible chat completion endpoints.

    Args:
        model: Model identifier. Defaults to ``settings.llm_model``.
        api_key: Credential. Falls back to ``QMESHA_LLM_API_KEY``, then to the
            conventional ``OPENAI_API_KEY`` so that standard environments work
            without QMesha-specific configuration.
        base_url: Endpoint override for compatible gateways. Falls back to
            ``QMESHA_LLM_BASE_URL`` and then ``OPENAI_API_BASE``.
        max_retries: Attempts per call before raising ``LLMError``.
    """

    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        max_retries: int = 3,
    ) -> None:
        self.model = model or settings.llm_model
        self.max_retries = max_retries
        # An explicitly supplied credential always wins, including an empty string,
        # which is how a caller requests offline behaviour without having to mutate
        # the process environment. Only fall back to configuration and environment
        # when the argument is omitted entirely.
        if api_key is not None:
            self._api_key: str | None = api_key
        else:
            self._api_key = settings.llm_api_key or os.getenv("OPENAI_API_KEY")
        if base_url is not None:
            self._base_url: str | None = base_url
        else:
            self._base_url = settings.llm_base_url or os.getenv("OPENAI_API_BASE")
        self._client: Any = None

    @property
    def available(self) -> bool:
        """Whether a credential is configured, and therefore whether calls can succeed."""
        return bool(self._api_key)

    @property
    def base_url(self) -> str | None:
        """
        The configured endpoint, or None when the SDK default applies.

        Exposed for diagnostics: knowing which gateway is in use is usually the
        first question when responses look wrong. The credential is deliberately
        not exposed.
        """
        return self._base_url

    def _ensure_client(self) -> Any:
        """
        Lazily construct the underlying SDK client.

        Importing inside the method keeps ``openai`` an optional dependency at
        import time, so that the rest of QMesha remains usable in environments
        where no model access is configured.
        """
        if self._client is not None:
            return self._client
        if not self.available:
            raise LLMUnavailableError(
                "No LLM credential configured. Set QMESHA_LLM_API_KEY (or "
                "OPENAI_API_KEY) to enable model-backed reasoning."
            )
        try:
            from openai import AsyncOpenAI
        except ImportError as exc:  # pragma: no cover - dependency guard
            raise LLMUnavailableError(
                "The 'openai' package is required for model-backed reasoning. "
                "Install it with: pip install openai"
            ) from exc

        kwargs: dict[str, Any] = {"api_key": self._api_key}
        if self._base_url:
            kwargs["base_url"] = self._base_url
        self._client = AsyncOpenAI(**kwargs)
        return self._client

    def _build_request(
        self,
        messages: list[dict[str, Any]],
        max_output_tokens: int,
        temperature: float | None,
        reasoning_effort: str | None,
        response_format: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """
        Assemble a provider-appropriate request payload.

        Token-cap and reasoning parameters are not portable across families:
        GPT-style models cap visible output with ``max_completion_tokens`` so that
        reasoning tokens are not counted against the answer, whereas Claude and
        Gemini use ``max_tokens``. Claude additionally requires its total budget to
        exceed any thinking budget. Encoding these rules here means callers can
        express intent once and switch models freely.
        """
        family = _family_of(self.model)
        request: dict[str, Any] = {"model": self.model, "messages": messages}
        extra_body: dict[str, Any] = {}

        if family == "gpt":
            request["max_completion_tokens"] = max_output_tokens
            if reasoning_effort:
                extra_body["reasoning"] = {"effort": reasoning_effort}
        elif family == "claude":
            request["max_tokens"] = max_output_tokens
            if reasoning_effort in {"medium", "high"}:
                # Reserve roughly half the budget for thinking, leaving the
                # remainder for the answer. Claude rejects budgets >= max_tokens.
                budget = max(1024, max_output_tokens // 2)
                request["max_tokens"] = max(max_output_tokens, budget + 512)
                extra_body["thinking"] = {"type": "enabled", "budget_tokens": budget}
        else:
            # Gemini and unknown providers: max_tokens is the portable choice.
            request["max_tokens"] = max_output_tokens
            if reasoning_effort:
                request["reasoning_effort"] = reasoning_effort

        # Reasoning models generally ignore or reject temperature; only send it
        # when the caller explicitly asks and no reasoning effort is requested.
        if temperature is not None and not reasoning_effort:
            request["temperature"] = temperature
        if response_format is not None:
            request["response_format"] = response_format
        if extra_body:
            request["extra_body"] = extra_body
        return request

    async def complete(
        self,
        messages: list[dict[str, Any]],
        max_output_tokens: int = 1024,
        temperature: float | None = None,
        reasoning_effort: str | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> LLMResponse:
        """
        Request a chat completion, retrying transient failures.

        Args:
            messages: Chat messages in OpenAI format.
            max_output_tokens: Cap on visible output tokens.
            temperature: Sampling temperature, when the model supports it.
            reasoning_effort: One of ``"low"``, ``"medium"``, ``"high"``.
            response_format: Optional OpenAI ``response_format`` specification.

        Raises:
            LLMUnavailableError: If no credential is configured.
            LLMError: If every attempt fails.
        """
        client = self._ensure_client()
        request = self._build_request(
            messages, max_output_tokens, temperature, reasoning_effort, response_format
        )

        last_error: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                completion = await client.chat.completions.create(**request)
                choice = completion.choices[0]
                content = choice.message.content or ""
                if not content.strip():
                    raise LLMError(
                        f"Model returned empty content (finish_reason="
                        f"{getattr(choice, 'finish_reason', 'unknown')})"
                    )
                raw_usage = getattr(completion, "usage", None)
                usage = LLMUsage(
                    prompt_tokens=getattr(raw_usage, "prompt_tokens", 0) or 0,
                    completion_tokens=getattr(raw_usage, "completion_tokens", 0) or 0,
                    _total_tokens=getattr(raw_usage, "total_tokens", None),
                )
                finish_reason = getattr(choice, "finish_reason", "stop") or "stop"
                logger.debug(
                    "llm_completion",
                    model=self.model,
                    attempt=attempt,
                    total_tokens=usage.total_tokens,
                    finish_reason=finish_reason,
                )
                return LLMResponse(
                    content=content,
                    model=self.model,
                    usage=usage,
                    finish_reason=finish_reason,
                )
            except Exception as exc:  # noqa: BLE001 - retry any transport/model error
                last_error = exc
                if attempt == self.max_retries:
                    break
                backoff = 2.0 ** (attempt - 1)
                logger.warning(
                    "llm_retry",
                    model=self.model,
                    attempt=attempt,
                    backoff_seconds=backoff,
                    error=str(exc),
                )
                await asyncio.sleep(backoff)

        raise LLMError(
            f"LLM call failed after {self.max_retries} attempts: {last_error}"
        ) from last_error

    async def complete_json(
        self,
        messages: list[dict[str, Any]],
        schema: dict[str, Any],
        schema_name: str = "response",
        max_output_tokens: int = 1024,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        """
        Request a completion constrained to a JSON schema and return parsed output.

        Structured output is used throughout QMesha wherever a model's answer
        feeds into control flow, because parsing prose for verdicts is brittle.
        ``strict`` mode and ``additionalProperties: False`` are set automatically,
        as compatible endpoints require both for schema enforcement.
        """
        enforced_schema = {**schema}
        enforced_schema.setdefault("additionalProperties", False)
        response_format = {
            "type": "json_schema",
            "json_schema": {
                "name": schema_name,
                "strict": True,
                "schema": enforced_schema,
            },
        }
        response = await self.complete(
            messages=messages,
            max_output_tokens=max_output_tokens,
            reasoning_effort=reasoning_effort,
            response_format=response_format,
        )
        parsed = response.json()
        if not isinstance(parsed, dict):
            raise LLMError(
                f"Expected a JSON object matching schema '{schema_name}', "
                f"got {type(parsed).__name__}"
            )
        return parsed


_default_client: LLMClient | None = None


def get_llm_client() -> LLMClient:
    """
    Return the process-wide default client.

    A single shared instance lets the underlying SDK pool connections across all
    agents and tools, which matters when a council deliberation fans out several
    concurrent calls.
    """
    global _default_client
    if _default_client is None:
        _default_client = LLMClient()
    return _default_client


def reset_llm_client() -> None:
    """Discard the cached default client. Intended for tests and reconfiguration."""
    global _default_client
    _default_client = None
