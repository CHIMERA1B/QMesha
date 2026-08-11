"""
QMesha Tracing — LangSmith integration for observability and optimization.

Provides:
- Automatic trace collection for all LLM calls
- Custom span creation for orchestrator nodes
- Feedback submission for TensorZero metric loops
- Configurable enable/disable via environment variables

Environment Variables:
    LANGSMITH_API_KEY: LangSmith API key
    LANGSMITH_PROJECT: Project name (default: "qmesha")
    LANGSMITH_TRACING_ENABLED: "true" to enable (default: "true" if API key present)
    TENSORZERO_GATEWAY_URL: TensorZero gateway for model routing
"""

from __future__ import annotations

import functools
import os
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime
from typing import Any

import structlog

logger = structlog.get_logger(__name__)


# ═══════════════════════════════════════════════════════════════
# Configuration
# ═══════════════════════════════════════════════════════════════


class TracingConfig:
    """Tracing configuration loaded from environment."""

    def __init__(self) -> None:
        self.langsmith_api_key: str = os.getenv("LANGSMITH_API_KEY", "")
        self.langsmith_project: str = os.getenv("LANGSMITH_PROJECT", "qmesha")
        self.langsmith_endpoint: str = os.getenv(
            "LANGSMITH_ENDPOINT", "https://api.smith.langchain.com"
        )
        self.tracing_enabled: bool = os.getenv(
            "LANGSMITH_TRACING_ENABLED", "true"
        ).lower() == "true" and bool(self.langsmith_api_key)
        self.tensorzero_gateway_url: str = os.getenv("TENSORZERO_GATEWAY_URL", "")
        self.tensorzero_enabled: bool = bool(self.tensorzero_gateway_url)

    @property
    def is_active(self) -> bool:
        """Whether any tracing backend is active."""
        return self.tracing_enabled or self.tensorzero_enabled


_config: TracingConfig | None = None


def get_tracing_config() -> TracingConfig:
    """Get or create the tracing configuration singleton."""
    global _config
    if _config is None:
        _config = TracingConfig()
    return _config


# ═══════════════════════════════════════════════════════════════
# LangSmith Client
# ═══════════════════════════════════════════════════════════════


_langsmith_client: Any = None


def get_langsmith_client() -> Any:
    """
    Lazily initialize the LangSmith client.

    Returns None when tracing is disabled or the dependency is absent, so callers
    must check before use. Typed as Any because langsmith is an optional import.
    """
    global _langsmith_client
    config = get_tracing_config()

    if not config.tracing_enabled:
        return None

    if _langsmith_client is None:
        try:
            from langsmith import Client

            _langsmith_client = Client(
                api_key=config.langsmith_api_key,
                api_url=config.langsmith_endpoint,
            )
            logger.info(
                "langsmith_initialized",
                project=config.langsmith_project,
                endpoint=config.langsmith_endpoint,
            )
        except ImportError:
            logger.warning("langsmith_not_installed", hint="pip install langsmith")
        except Exception as e:
            logger.warning("langsmith_init_failed", error=str(e))

    return _langsmith_client


# ═══════════════════════════════════════════════════════════════
# LangChain Callbacks for LangGraph Integration
# ═══════════════════════════════════════════════════════════════


def get_langsmith_callbacks() -> list[Any]:
    """
    Get LangSmith callback handlers for LangGraph/LangChain integration.

    Returns a list of callbacks that can be passed to LangGraph's compiled graph
    invocation for automatic trace collection. Tracing is optional, so a missing
    dependency yields an empty list rather than an error.
    """
    config = get_tracing_config()

    if not config.tracing_enabled:
        return []

    try:
        from langchain_core.tracers import LangChainTracer

        tracer = LangChainTracer(
            project_name=config.langsmith_project,
        )
        return [tracer]
    except ImportError:
        logger.debug("langchain_tracer_not_available")
        return []
    except Exception as e:
        logger.warning("langsmith_callbacks_failed", error=str(e))
        return []


# ═══════════════════════════════════════════════════════════════
# Span Management
# ═══════════════════════════════════════════════════════════════


class Span:
    """A tracing span for measuring operations."""

    def __init__(
        self,
        name: str,
        run_type: str = "chain",
        inputs: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        parent_run_id: str | None = None,
    ) -> None:
        self.name = name
        self.run_type = run_type
        self.run_id = str(uuid.uuid4())
        self.parent_run_id = parent_run_id
        self.inputs = inputs or {}
        self.metadata = metadata or {}
        self.outputs: dict[str, Any] = {}
        self.error: str | None = None
        self.start_time: float = 0
        self.end_time: float = 0
        self._langsmith_run: Any = None

    @property
    def duration_ms(self) -> float:
        """Duration in milliseconds."""
        if self.end_time and self.start_time:
            return (self.end_time - self.start_time) * 1000
        return 0

    def start(self) -> Span:
        """Start the span timer and create LangSmith run."""
        self.start_time = time.time()
        config = get_tracing_config()

        if config.tracing_enabled:
            client = get_langsmith_client()
            if client:
                try:
                    self._langsmith_run = client.create_run(
                        name=self.name,
                        run_type=self.run_type,
                        inputs=self.inputs,
                        extra={"metadata": self.metadata},
                        project_name=config.langsmith_project,
                        id=self.run_id,
                        parent_run_id=self.parent_run_id,
                    )
                except Exception as e:
                    logger.debug("span_create_failed", error=str(e))

        return self

    def end(self, outputs: dict[str, Any] | None = None, error: str | None = None) -> None:
        """End the span and submit to LangSmith."""
        self.end_time = time.time()
        self.outputs = outputs or {}
        self.error = error
        config = get_tracing_config()

        if config.tracing_enabled:
            client = get_langsmith_client()
            if client:
                try:
                    client.update_run(
                        run_id=self.run_id,
                        outputs=self.outputs,
                        error=self.error,
                        end_time=datetime.now(UTC),
                    )
                except Exception as e:
                    logger.debug("span_end_failed", error=str(e))

        logger.debug(
            "span_completed",
            name=self.name,
            duration_ms=round(self.duration_ms, 2),
            has_error=bool(self.error),
        )


@asynccontextmanager
async def trace_span(
    name: str,
    run_type: str = "chain",
    inputs: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
    parent_run_id: str | None = None,
) -> AsyncIterator[Span]:
    """
    Async context manager for creating traced spans.

    Usage:
        async with trace_span("classify_goal", inputs={"goal": goal}) as span:
            result = await do_classification(goal)
            span.outputs = {"category": result}
    """
    span = Span(
        name=name,
        run_type=run_type,
        inputs=inputs,
        metadata=metadata,
        parent_run_id=parent_run_id,
    )
    span.start()

    try:
        yield span
        span.end(outputs=span.outputs)
    except Exception as e:
        span.end(error=str(e))
        raise


@contextmanager
def trace_span_sync(
    name: str,
    run_type: str = "chain",
    inputs: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
) -> Iterator[Span]:
    """Synchronous version of trace_span."""
    span = Span(name=name, run_type=run_type, inputs=inputs, metadata=metadata)
    span.start()

    try:
        yield span
        span.end(outputs=span.outputs)
    except Exception as e:
        span.end(error=str(e))
        raise


# ═══════════════════════════════════════════════════════════════
# Feedback Submission (for TensorZero optimization loops)
# ═══════════════════════════════════════════════════════════════


async def submit_feedback(
    run_id: str,
    metric_name: str,
    score: float,
    comment: str | None = None,
) -> bool:
    """
    Submit feedback for a traced run to enable optimization.

    This feeds into TensorZero's metric system for model routing
    and prompt optimization.

    Args:
        run_id: The run/span ID to attach feedback to.
        metric_name: Name of the metric (must match tensorzero_config.yaml).
        score: Numeric score (interpretation depends on metric type).
        comment: Optional human-readable comment.

    Returns:
        True if feedback was submitted successfully.
    """
    config = get_tracing_config()

    if not config.tracing_enabled:
        return False

    client = get_langsmith_client()
    if not client:
        return False

    try:
        client.create_feedback(
            run_id=run_id,
            key=metric_name,
            score=score,
            comment=comment,
        )
        logger.info(
            "feedback_submitted",
            run_id=run_id,
            metric=metric_name,
            score=score,
        )
        return True
    except Exception as e:
        logger.warning("feedback_submission_failed", error=str(e))
        return False


# ═══════════════════════════════════════════════════════════════
# Decorator for Automatic Tracing
# ═══════════════════════════════════════════════════════════════


def traced(
    name: str | None = None,
    run_type: str = "chain",
    metadata: dict[str, Any] | None = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """
    Decorator to automatically trace async functions.

    Only argument counts and keyword names are recorded, never argument values,
    so that decorating a function cannot leak prompts or credentials into traces.

    Usage:
        @traced("classify_goal", run_type="llm")
        async def classify_goal(state):
            ...
    """

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            span_name = name or func.__name__
            inputs = {"args_count": len(args), "kwargs_keys": list(kwargs.keys())}

            async with trace_span(
                span_name,
                run_type=run_type,
                inputs=inputs,
                metadata=metadata,
            ) as span:
                result = await func(*args, **kwargs)
                span.outputs = {"result_type": type(result).__name__}
                return result

        return wrapper

    return decorator


# ═══════════════════════════════════════════════════════════════
# Initialization
# ═══════════════════════════════════════════════════════════════


def initialize_tracing() -> dict[str, Any]:
    """
    Initialize tracing subsystem. Call once at application startup.

    Sets up LangSmith environment variables for automatic LangChain tracing
    and validates configuration.

    Returns:
        Status dict with enabled backends.
    """
    config = get_tracing_config()

    status: dict[str, Any] = {
        "langsmith_enabled": config.tracing_enabled,
        "langsmith_project": config.langsmith_project if config.tracing_enabled else None,
        "tensorzero_enabled": config.tensorzero_enabled,
        "tensorzero_url": config.tensorzero_gateway_url if config.tensorzero_enabled else None,
    }

    if config.tracing_enabled:
        # Set environment variables for automatic LangChain/LangGraph tracing
        os.environ["LANGCHAIN_TRACING_V2"] = "true"
        os.environ["LANGCHAIN_API_KEY"] = config.langsmith_api_key
        os.environ["LANGCHAIN_PROJECT"] = config.langsmith_project
        os.environ["LANGCHAIN_ENDPOINT"] = config.langsmith_endpoint

        logger.info(
            "tracing_initialized",
            langsmith=True,
            project=config.langsmith_project,
        )
    else:
        os.environ["LANGCHAIN_TRACING_V2"] = "false"
        logger.info("tracing_disabled", reason="no LANGSMITH_API_KEY")

    if config.tensorzero_enabled:
        logger.info(
            "tensorzero_configured",
            gateway_url=config.tensorzero_gateway_url,
        )

    return status
