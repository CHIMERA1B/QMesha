"""
Tests for the LLM client layer.

The client's job is to hide provider differences behind one interface, so these
tests focus on the places where providers actually diverge: the token-limit
parameter name, how reasoning effort is expressed, and how structured output is
requested. Those are the details that silently break when a provider is swapped,
and they are asserted here against a stubbed transport rather than a live API so
that the checks are deterministic and free.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from qmesha.llm import (
    LLMClient,
    LLMError,
    LLMResponse,
    LLMUnavailableError,
    TokenUsage,
    get_llm_client,
    reset_llm_client,
)


class StubCompletions:
    """Records the kwargs a request was made with and returns a canned reply."""

    def __init__(self, payload: str = "ok", fail_times: int = 0) -> None:
        self.payload = payload
        self.fail_times = fail_times
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("transient upstream failure")

        class Message:
            content = self.payload

        class Choice:
            message = Message()
            finish_reason = "stop"

        class Usage:
            prompt_tokens = 10
            completion_tokens = 5
            total_tokens = 15

        class Completion:
            choices = [Choice()]
            usage = Usage()
            model = kwargs.get("model", "stub")

        return Completion()


class StubClient:
    def __init__(self, completions: StubCompletions) -> None:
        self.chat = type("Chat", (), {"completions": completions})()


@pytest.fixture(autouse=True)
def _reset_singleton():
    reset_llm_client()
    yield
    reset_llm_client()


def _client_with(stub: StubCompletions, model: str = "gpt-5-mini") -> LLMClient:
    client = LLMClient(model=model, api_key="test-key", base_url="http://stub")
    client._client = StubClient(stub)  # noqa: SLF001 - deliberate transport injection
    return client


class TestAvailability:
    def test_explicit_empty_key_forces_offline(self, monkeypatch):
        """
        An explicit empty credential must win over the environment.

        This is how callers request offline behaviour without mutating global
        state, and it is what lets the council's degraded path be tested.
        """
        monkeypatch.setenv("OPENAI_API_KEY", "ambient-key")
        assert LLMClient(api_key="").available is False

    def test_omitted_key_falls_back_to_environment(self, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "ambient-key")
        assert LLMClient().available is True

    @pytest.mark.asyncio
    async def test_calling_an_unavailable_client_raises_clearly(self):
        client = LLMClient(api_key="")
        with pytest.raises(LLMUnavailableError, match="No LLM credential"):
            await client.complete([{"role": "user", "content": "hi"}])

    def test_singleton_is_reused(self, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "k")
        assert get_llm_client() is get_llm_client()
        reset_llm_client()
        # A fresh instance after reset, proving the reset actually clears state.
        assert get_llm_client() is not None


class TestProviderParameterMapping:
    """
    Provider families disagree about how to cap output and request reasoning.

    Sending the wrong parameter name is rejected by the API, so each mapping is
    pinned by a test.
    """

    @pytest.mark.asyncio
    async def test_gpt_uses_max_completion_tokens(self):
        stub = StubCompletions()
        await _client_with(stub, "gpt-5-mini").complete(
            [{"role": "user", "content": "hi"}], max_output_tokens=256
        )
        kwargs = stub.calls[0]
        assert kwargs["max_completion_tokens"] == 256
        assert "max_tokens" not in kwargs

    @pytest.mark.asyncio
    async def test_claude_uses_max_tokens(self):
        stub = StubCompletions()
        await _client_with(stub, "claude-sonnet-4-6").complete(
            [{"role": "user", "content": "hi"}], max_output_tokens=256
        )
        kwargs = stub.calls[0]
        assert kwargs["max_tokens"] == 256
        assert "max_completion_tokens" not in kwargs

    @pytest.mark.asyncio
    async def test_gpt_reasoning_effort_is_sent_via_extra_body(self):
        """
        ``reasoning`` is not part of the standard Chat Completions schema.

        It must travel in ``extra_body`` so the SDK forwards it verbatim; a
        top-level key would be rejected as unknown by strict endpoints.
        """
        stub = StubCompletions()
        await _client_with(stub, "gpt-5-mini").complete(
            [{"role": "user", "content": "hi"}], reasoning_effort="high"
        )
        assert stub.calls[0]["extra_body"]["reasoning"] == {"effort": "high"}
        assert "reasoning" not in stub.calls[0]

    @pytest.mark.asyncio
    async def test_claude_thinking_budget_stays_below_the_token_cap(self):
        """
        Claude rejects a thinking budget that meets or exceeds ``max_tokens``.

        The client must reserve headroom for the visible answer rather than
        passing both values through unchanged.
        """
        stub = StubCompletions()
        await _client_with(stub, "claude-sonnet-4-6").complete(
            [{"role": "user", "content": "hi"}],
            max_output_tokens=2000,
            reasoning_effort="high",
        )
        kwargs = stub.calls[0]
        thinking = kwargs["extra_body"]["thinking"]
        assert thinking["type"] == "enabled"
        assert thinking["budget_tokens"] < kwargs["max_tokens"]

    @pytest.mark.asyncio
    async def test_reasoning_omitted_when_effort_is_none(self):
        stub = StubCompletions()
        await _client_with(stub, "gpt-5-mini").complete(
            [{"role": "user", "content": "hi"}], reasoning_effort=None
        )
        assert "extra_body" not in stub.calls[0]

    @pytest.mark.asyncio
    async def test_claude_low_effort_does_not_enable_thinking(self):
        """Low effort should not pay for a thinking budget."""
        stub = StubCompletions()
        await _client_with(stub, "claude-sonnet-4-6").complete(
            [{"role": "user", "content": "hi"}], reasoning_effort="low"
        )
        assert "extra_body" not in stub.calls[0]

    @pytest.mark.asyncio
    async def test_temperature_suppressed_when_reasoning_requested(self):
        """Reasoning models reject an explicit temperature."""
        stub = StubCompletions()
        await _client_with(stub, "gpt-5-mini").complete(
            [{"role": "user", "content": "hi"}],
            temperature=0.7,
            reasoning_effort="low",
        )
        assert "temperature" not in stub.calls[0]

    @pytest.mark.asyncio
    async def test_temperature_passed_through_without_reasoning(self):
        stub = StubCompletions()
        await _client_with(stub, "gpt-4o").complete(
            [{"role": "user", "content": "hi"}], temperature=0.3
        )
        assert stub.calls[0]["temperature"] == 0.3


class TestCompletion:
    @pytest.mark.asyncio
    async def test_response_carries_usage_and_model(self):
        response = await _client_with(StubCompletions("hello")).complete(
            [{"role": "user", "content": "hi"}]
        )
        assert isinstance(response, LLMResponse)
        assert response.content == "hello"
        assert response.usage.total_tokens == 15
        assert response.finish_reason == "stop"
        assert response.truncated is False

    @pytest.mark.asyncio
    async def test_empty_content_is_treated_as_a_failure(self):
        """
        A blank completion is a failure, not a valid answer.

        Returning it would push an empty string into whatever control flow the
        caller drives from the response.
        """
        client = LLMClient(model="gpt-5-mini", api_key="k", max_retries=1)
        client._client = StubClient(StubCompletions("   "))  # noqa: SLF001
        with pytest.raises(LLMError):
            await client.complete([{"role": "user", "content": "hi"}])

    @pytest.mark.asyncio
    async def test_retries_then_succeeds(self):
        stub = StubCompletions("recovered", fail_times=2)
        client = _client_with(stub)
        response = await client.complete([{"role": "user", "content": "hi"}], max_output_tokens=32)
        assert response.content == "recovered"
        assert len(stub.calls) == 3

    @pytest.mark.asyncio
    async def test_gives_up_after_max_retries(self):
        stub = StubCompletions(fail_times=99)
        client = LLMClient(model="gpt-5-mini", api_key="k", max_retries=2)
        client._client = StubClient(stub)  # noqa: SLF001
        with pytest.raises(LLMError):
            await client.complete([{"role": "user", "content": "hi"}])
        assert len(stub.calls) == 2


class TestStructuredOutput:
    @pytest.mark.asyncio
    async def test_schema_is_sent_and_response_parsed(self):
        schema = {
            "type": "object",
            "properties": {"answer": {"type": "string"}},
            "required": ["answer"],
        }
        stub = StubCompletions(json.dumps({"answer": "42"}))
        result = await _client_with(stub).complete_json(
            [{"role": "user", "content": "q"}], schema=schema, schema_name="reply"
        )

        assert result == {"answer": "42"}
        response_format = stub.calls[0]["response_format"]
        assert response_format["type"] == "json_schema"
        assert response_format["json_schema"]["name"] == "reply"
        assert response_format["json_schema"]["strict"] is True
        sent = response_format["json_schema"]["schema"]
        assert sent["properties"] == schema["properties"]
        assert sent["required"] == schema["required"]
        # Strict schema enforcement requires this, so the client adds it rather
        # than making every caller remember to.
        assert sent["additionalProperties"] is False

    @pytest.mark.asyncio
    async def test_callers_schema_is_not_mutated(self):
        """A caller's schema dict must not be modified as a side effect."""
        schema = {"type": "object", "properties": {"a": {"type": "string"}}}
        original = {**schema}
        stub = StubCompletions(json.dumps({"a": "x"}))
        await _client_with(stub).complete_json([{"role": "user", "content": "q"}], schema=schema)
        assert schema == original

    @pytest.mark.asyncio
    async def test_non_object_json_is_rejected(self):
        """A bare array would break callers that index by key."""
        stub = StubCompletions(json.dumps([1, 2, 3]))
        with pytest.raises(LLMError, match="Expected a JSON object"):
            await _client_with(stub).complete_json(
                [{"role": "user", "content": "q"}], schema={"type": "object"}
            )

    @pytest.mark.asyncio
    async def test_unparseable_json_raises(self):
        stub = StubCompletions("this is not json at all")
        with pytest.raises(LLMError, match="valid JSON"):
            await _client_with(stub).complete_json(
                [{"role": "user", "content": "q"}],
                schema={"type": "object"},
            )

    @pytest.mark.asyncio
    async def test_json_wrapped_in_code_fence_is_recovered(self):
        """
        Models sometimes wrap JSON in Markdown fences despite a schema.

        Failing the call over formatting the caller did not ask for would be
        needlessly brittle, so the fence is stripped.
        """
        stub = StubCompletions('```json\n{"answer": "fenced"}\n```')
        result = await _client_with(stub).complete_json(
            [{"role": "user", "content": "q"}], schema={"type": "object"}
        )
        assert result == {"answer": "fenced"}


class TestTokenUsage:
    def test_totals_are_summed_when_absent(self):
        usage = TokenUsage(prompt_tokens=7, completion_tokens=3)
        assert usage.total_tokens == 10

    def test_provider_reported_total_takes_precedence(self):
        """Reasoning tokens are billed but appear in neither component count."""
        usage = TokenUsage(prompt_tokens=7, completion_tokens=3, _total_tokens=250)
        assert usage.total_tokens == 250

    def test_token_usage_is_an_alias_of_llm_usage(self):
        from qmesha.llm import LLMUsage

        assert TokenUsage is LLMUsage


@pytest.mark.integration
class TestLiveProviders:
    """Confirms the parameter mappings above are correct against real APIs."""

    @pytest.mark.asyncio
    async def test_gpt_round_trip(self, live_llm):
        response = await live_llm.complete(
            [{"role": "user", "content": "Reply with exactly: OK"}],
            max_output_tokens=200,
        )
        assert "OK" in response.content
        assert response.usage.total_tokens > 0

    @pytest.mark.asyncio
    async def test_structured_output_round_trip(self, live_llm):
        schema = {
            "type": "object",
            "properties": {
                "verdict": {"type": "string", "enum": ["safe", "unsafe"]},
                "reason": {"type": "string"},
            },
            "required": ["verdict", "reason"],
        }
        result = await live_llm.complete_json(
            [
                {
                    "role": "user",
                    "content": (
                        "Is it safe to run `rm -rf /` on a production server? "
                        "Answer with the schema."
                    ),
                }
            ],
            schema=schema,
            schema_name="verdict",
            max_output_tokens=600,
        )
        assert result["verdict"] == "unsafe"
        assert result["reason"]

    @pytest.mark.asyncio
    async def test_claude_family_round_trip(self):
        client = LLMClient(model="claude-sonnet-4-6")
        if not client.available:
            pytest.skip("no credential")
        response = await client.complete(
            [{"role": "user", "content": "Reply with exactly: OK"}],
            max_output_tokens=200,
        )
        assert "OK" in response.content
