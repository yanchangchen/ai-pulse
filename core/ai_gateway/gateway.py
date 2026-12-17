"""
Model Gateway - Routes tasks to models with fallback, validation, and provenance.
"""
import asyncio
import os
import time
import json
import jsonschema
import logging
from typing import Optional, List, Dict, Any
from dataclasses import dataclass

from .contracts import (
    AITaskRequest,
    AITaskResult,
    TaskType,
    QualityLevel,
    ErrorType,
    Provenance,
    ValidationResult,
)
from .providers import CloudflareProvider, GeminiProvider, QwenCloudProvider
from .providers.base import ProviderAdapter
from .deterministic import (
    rule_categorise,
    extractive_summarise,
    keyword_extract,
    statistical_projection,
)
from config.settings import (
    GEMINI_API_KEY,
    QWEN_API_KEY,
    QWEN_BASE_URL,
    EMBEDDING_PROVIDER,
    EMBEDDING_ROUTE_PRIMARY,
    CF_ACCOUNT_ID,
    CF_API_TOKEN,
    CLOUDFLARE_EMBEDDING_MODEL,
)

logger = logging.getLogger(__name__)


@dataclass
class ModelHealth:
    """Tracks health state of a model."""
    provider: str
    model: str
    available: bool = True
    error_rate: float = 0.0
    consecutive_failures: int = 0
    last_check: float = 0
    last_failure: float = 0.0  # monotonic-ish wall clock of most recent failure
    status: str = "healthy"  # healthy, degraded, unavailable


class ModelGateway:
    """Main gateway for executing AI tasks with routing, fallback, and provenance."""

    def __init__(self, routing_config: Optional[Dict] = None):
        self.routing_config = routing_config or self._default_routing_config()
        self.providers: Dict[str, ProviderAdapter] = {}
        self.health: Dict[str, ModelHealth] = {}
        # Circuit-breaker cooldown: a model latched 'unavailable' is retried
        # (half-open) this many seconds after its last failure, so a transient
        # Qwen Cloud outage doesn't permanently demote the primary model for
        # the rest of the process lifetime.
        self.health_reset_seconds = float(
            os.getenv("GATEWAY_HEALTH_RESET_SECONDS", "300")
        )
        self._init_providers()

    def _default_routing_config(self) -> Dict:
        """Default routing policy configuration."""
        return {
            "model_registry": {
                "gemini-3.5-flash-lite": {
                    "provider": "google",
                    "model": "gemini-3.5-flash-lite",
                    "tasks": ["categorise", "extract", "summarise", "evaluate"],
                    "cost_class": "low",
                    "priority": 1,
                    "thinking_level": "minimal",
                },
                "gemini-3.8-flash": {
                    "provider": "google",
                    "model": "gemini-3.8-flash",
                    "tasks": ["categorise", "extract", "summarise", "synthesise", "evaluate", "sage_chat",
                              "sage_scout", "sage_factcheck", "sage_analyst", "sage_condense", "sage_followups"],
                    "cost_class": "medium",
                    "priority": 2,
                    "thinking_level": "low",
                },
                "gemini-3.6-flash": {
                    "provider": "google",
                    "model": "gemini-3.6-flash",
                    "tasks": ["summarise", "synthesise", "project", "sage_chat",
                              "sage_scout", "sage_factcheck", "sage_analyst", "sage_condense", "sage_followups"],
                    "cost_class": "medium",
                    "priority": 3,
                    "thinking_level": "medium",
                },
                "qwen3.8-flash": {
                    "provider": "qwen",
                    "model": "qwen3.8-flash",
                    "tasks": ["categorise", "extract", "summarise", "synthesise", "project", "evaluate", "sage_chat",
                              "sage_scout", "sage_factcheck", "sage_analyst", "sage_condense", "sage_followups"],
                    "cost_class": "low",
                    "priority": 1,
                    "context_window": 1_000_000,
                },
                # DeepSeek served through the same QwenCloud
                # OpenAI-compatible endpoint (2026-12-17, after the Gemini
                # free tier ran out).  Preferred for the mechanical tasks
                # (categorise/extract) and the judges: on the 11.2 v9 judge
                # prompt it tracks the calibrated qwen3.8-flash scores at
                # lower latency, while deepseek-v4-flash-0731 is too lenient.
                "deepseek-v4.1-flash": {
                    "provider": "qwen",
                    "model": "deepseek-v4.1-flash",
                    "tasks": ["categorise", "extract", "evaluate"],
                    "cost_class": "low",
                    "priority": 1,
                    "context_window": 1_000_000,
                },
                # Dense embeddings (Phase 3).  gemini-embedding-001 is a
                # single embedding-only model — it never serves generation
                # tasks, and generation models never serve embeddings.
                "gemini-embedding-001": {
                    "provider": "google",
                    "model": "gemini-embedding-001",
                    "tasks": ["embedding"],
                    "cost_class": "low",
                    "priority": 1,
                },
                # Cloudflare Workers AI (Phase 3.5, Option A).  bge-base-en-v1.5
                # is also 768-dim, but its vectors live in a different space
                # than Gemini's — the two routes must never be mixed.
                "cloudflare-bge-base-en-v1.5": {
                    "provider": "cloudflare",
                    "model": CLOUDFLARE_EMBEDDING_MODEL,
                    "tasks": ["embedding"],
                    "cost_class": "free",
                    "priority": 1,
                },
            },
            "routing_policies": {
                "categorise": {
                    "primary": "deepseek-v4.1-flash",
                    "fallback": [
                        "qwen3.8-flash",
                        "gemini-3.8-flash",
                    ],
                    "deterministic_fallback": True,
                },
                "extract": {
                    "primary": "deepseek-v4.1-flash",
                    "fallback": [
                        "qwen3.8-flash",
                        "gemini-3.8-flash",
                    ],
                    "deterministic_fallback": True,
                },
                "summarise": {
                    "primary": "qwen3.8-flash",
                    "fallback": [
                        "gemini-3.6-flash",
                        "gemini-3.8-flash",
                    ],
                    "deterministic_fallback": True,
                },
                "synthesise": {
                    "primary": "qwen3.8-flash",
                    "fallback": [
                        "gemini-3.6-flash",
                        "gemini-3.8-flash",
                    ],
                    "deterministic_fallback": True,
                },
                "project": {
                    "primary": "qwen3.8-flash",
                    "fallback": [
                        "gemini-3.6-flash",
                        "gemini-3.8-flash",
                    ],
                    "deterministic_fallback": True,
                },
                # LLM-as-judge evaluation: DeepSeek-first (Gemini's free tier is
                # rate-limited), Qwen as fallback, Gemini last, and NO
                # deterministic fallback — a rule-based substitute for a
                # judge verdict is meaningless, so total failure surfaces to
                # the evaluator, which excludes the sample and counts it in
                # raw_metrics.
                "evaluate": {
                    "primary": "deepseek-v4.1-flash",
                    "fallback": [
                        "qwen3.8-flash",
                        "gemini-3.8-flash",
                    ],
                    "deterministic_fallback": False,
                },
                # Sage conversational chat: Qwen Cloud-primary (matches the
                # old direct-LLMClient behaviour — Qwen is Sage's engine),
                # Gemini as the safety net, and NO deterministic fallback —
                # a rule-based stand-in for Sage's persona would fabricate
                # an "analysis", so total failure surfaces as a friendly
                # notice string instead.
                "sage_chat": {
                    "primary": "qwen3.8-flash",
                    "fallback": [
                        "gemini-3.6-flash",
                        "gemini-3.8-flash",
                    ],
                    "deterministic_fallback": False,
                },
                # Phase 7 deep-research agents: same routing shape as
                # sage_chat (Qwen primary, Gemini safety net, no
                # deterministic stand-in).  Separate policies so each stage
                # is independently tunable and auditable in llm_calls.
                "sage_scout": {
                    "primary": "qwen3.8-flash",
                    "fallback": [
                        "gemini-3.6-flash",
                        "gemini-3.8-flash",
                    ],
                    "deterministic_fallback": False,
                },
                "sage_factcheck": {
                    "primary": "qwen3.8-flash",
                    "fallback": [
                        "gemini-3.6-flash",
                        "gemini-3.8-flash",
                    ],
                    "deterministic_fallback": False,
                },
                "sage_analyst": {
                    "primary": "qwen3.8-flash",
                    "fallback": [
                        "gemini-3.6-flash",
                        "gemini-3.8-flash",
                    ],
                    "deterministic_fallback": False,
                },
                # Phase 9.2 follow-up condensation: same shape as the other
                # Sage tasks; a failed rewrite degrades to the raw question
                # in core/sage_agent.condense_question, never a stand-in.
                "sage_condense": {
                    "primary": "qwen3.8-flash",
                    "fallback": [
                        "gemini-3.6-flash",
                        "gemini-3.8-flash",
                    ],
                    "deterministic_fallback": False,
                },
                # Phase 9.6 follow-up suggestions: same shape; a failed
                # suggestion call simply renders no chips.
                "sage_followups": {
                    "primary": "qwen3.8-flash",
                    "fallback": [
                        "gemini-3.6-flash",
                        "gemini-3.8-flash",
                    ],
                    "deterministic_fallback": False,
                },
                # Dense embeddings: one explicitly selected provider, never a
                # cross-model fallback.  Cosine distance is only meaningful
                # within a single model's vector space, so a Gemini fallback
                # for Cloudflare (or vice versa) would silently poison the
                # index — if the primary fails, skip the batch and let the
                # DB-as-cursor backfill retry later.  Like EVALUATE/SAGE_CHAT
                # there is no prompt template and no deterministic fallback:
                # a rule-based embedding is meaningless.
                #
                # EMBEDDING_PROVIDER is the deliberate switch (default
                # "gemini"); adding Cloudflare credentials alone must not
                # move the live route.
                "embedding": {
                    "primary": EMBEDDING_ROUTE_PRIMARY.get(
                        EMBEDDING_PROVIDER,
                        EMBEDDING_ROUTE_PRIMARY["gemini"],
                    ),
                    "fallback": [],
                    "deterministic_fallback": False,
                },
            },
        }

    def _init_providers(self):
        """Initialize provider adapters from config and environment.

        API keys come from ``config.settings`` which resolves in order
        ``st.secrets`` → ``.streamlit/secrets.toml`` → env vars → default,
        so keys stored only in secrets.toml are visible to the gateway
        (a bare ``os.getenv`` would miss them and leave the gateway with
        zero providers, silently degrading every task to deterministic
        fallback).
        """
        # Google Gemini
        gemini_key = GEMINI_API_KEY
        if gemini_key:
            try:
                for name, cfg in self.routing_config["model_registry"].items():
                    if cfg["provider"] == "google":
                        self.providers[name] = GeminiProvider(
                            api_key=gemini_key,
                            model=cfg["model"],
                            thinking_level=cfg.get("thinking_level", "low"),
                            request_timeout=float(os.getenv("GEMINI_REQUEST_TIMEOUT", "30")),
                        )
                        self.health[name] = ModelHealth(
                            provider="google", model=cfg["model"]
                        )
            except ImportError as e:
                logger.warning(f"Gemini provider not available: {e}")

        # Qwen Cloud (OpenAI-compatible chat completions)
        qwen_key = QWEN_API_KEY
        qwen_url = QWEN_BASE_URL
        if qwen_key:
            for name, cfg in self.routing_config["model_registry"].items():
                if cfg["provider"] == "qwen":
                    self.providers[name] = QwenCloudProvider(
                        base_url=qwen_url,
                        api_key=qwen_key,
                        model=cfg["model"],
                        request_timeout=float(os.getenv("QWEN_REQUEST_TIMEOUT", "180")),
                        context_window=cfg.get("context_window", 131072),
                    )
                    self.health[name] = ModelHealth(
                        provider="qwen", model=cfg["model"]
                    )
        else:
            logger.warning(
                "QWEN_API_KEY is not configured; Qwen Cloud primaries "
                "(summarise/synthesise/project/sage_chat) will be skipped and "
                "every task will fall back to Gemini. Add QWEN_API_KEY (or "
                "DASHSCOPE_API_KEY) to secrets.toml or the environment."
            )

        # Cloudflare Workers AI (embedding-only, Phase 3.5 Option A).
        # Registering the adapter is NOT the same as selecting it: the
        # embedding route follows EMBEDDING_PROVIDER, so credentials alone
        # never move live traffic.
        if CF_ACCOUNT_ID and CF_API_TOKEN:
            try:
                for name, cfg in self.routing_config["model_registry"].items():
                    if cfg["provider"] == "cloudflare":
                        self.providers[name] = CloudflareProvider(
                            account_id=CF_ACCOUNT_ID,
                            api_token=CF_API_TOKEN,
                            model=cfg["model"],
                            request_timeout=float(
                                os.getenv("CLOUDFLARE_REQUEST_TIMEOUT", "30")
                            ),
                        )
                        self.health[name] = ModelHealth(
                            provider="cloudflare", model=cfg["model"]
                        )
            except Exception as e:
                logger.warning(f"Cloudflare provider not available: {e}")
        elif EMBEDDING_PROVIDER == "cloudflare":
            logger.warning(
                "EMBEDDING_PROVIDER=cloudflare but CF_ACCOUNT_ID/CF_API_TOKEN "
                "are missing; embedding batches will be skipped until the "
                "credentials are configured"
            )

        if EMBEDDING_PROVIDER not in EMBEDDING_ROUTE_PRIMARY:
            logger.warning(
                "Unknown EMBEDDING_PROVIDER %r; the embedding route falls "
                "back to 'gemini'. Valid values: %s",
                EMBEDDING_PROVIDER,
                sorted(EMBEDDING_ROUTE_PRIMARY),
            )

        logger.info(f"Initialized providers: {list(self.providers.keys())}")

    def _get_routing_policy(self, task: TaskType) -> Dict:
        return self.routing_config["routing_policies"].get(task.value, {})

    def _build_candidate_chain(self, task: TaskType) -> List[str]:
        """Build ordered list of model candidates for a task."""
        policy = self._get_routing_policy(task)
        candidates = [policy.get("primary")] + policy.get("fallback", [])
        return [c for c in candidates if c in self.providers]

    def _check_context_fit(self, model_key: str, input_tokens: int) -> bool:
        """Check if model's context window can accommodate the input."""
        provider = self.providers.get(model_key)
        if not provider:
            return False
        caps = provider.get_capabilities()
        context_window = caps.get("context_window", 4096)
        max_input = int(context_window * 0.6)  # Reserve 40% for output + system
        return input_tokens <= max_input

    def _is_healthy(self, model_key: str) -> bool:
        h = self.health.get(model_key)
        if h is None:
            return False
        if h.status != "unavailable":
            return True
        # Circuit-breaker half-open: once the cooldown has elapsed, let the
        # model prove itself again instead of staying latched off forever.
        # It comes back as 'degraded' with 3 strikes, so two more failures
        # re-latch it; a single success fully restores it.
        if time.time() - h.last_failure >= self.health_reset_seconds:
            h.status = "degraded"
            h.consecutive_failures = 3
            logger.info(
                f"Health auto-reset: '{model_key}' cooled down after "
                f"{self.health_reset_seconds:.0f}s; retrying as degraded"
            )
            return True
        return False

    def _classify_error(self, error: Exception) -> ErrorType:
        err_str = str(error).lower()
        if any(x in err_str for x in ["timeout", "429", "500", "502", "503", "504", "connection"]):
            return ErrorType.RETRYABLE
        if any(x in err_str for x in ["auth", "401", "403", "invalid key", "unsupported"]):
            return ErrorType.NON_RETRYABLE
        if any(x in err_str for x in ["json", "schema", "validation", "parse", "empty"]):
            return ErrorType.OUTPUT_FAILURE
        return ErrorType.RETRYABLE

    def _record_failure(self, model_key: str):
        h = self.health.get(model_key)
        if not h:
            return
        h.consecutive_failures += 1
        h.last_failure = time.time()
        if h.consecutive_failures >= 5 and h.status != "unavailable":
            h.status = "unavailable"
            logger.warning(
                f"Model '{model_key}' marked UNAVAILABLE after "
                f"{h.consecutive_failures} consecutive failures; auto-resets "
                f"{self.health_reset_seconds:.0f}s after the last failure"
            )
        elif h.consecutive_failures >= 3 and h.status == "healthy":
            h.status = "degraded"
            logger.info(
                f"Model '{model_key}' degraded after "
                f"{h.consecutive_failures} consecutive failures"
            )

    def _record_success(self, model_key: str):
        h = self.health.get(model_key)
        if h:
            h.consecutive_failures = 0
            h.status = "healthy"

    def _log_call(
        self, provenance: Provenance, success: bool, model_key: Optional[str]
    ) -> None:
        """Mirror a completed call to the Supabase ``llm_calls`` table.

        Best-effort by design: observability must never reduce
        availability, so any failure here (Supabase down, table missing,
        import error) is swallowed at DEBUG level and the task result is
        returned untouched. ``model_key`` (registry key) resolves the
        ``cost_class`` label; failures have no model to attribute.
        """
        try:
            from core.ai_gateway.call_log import record_call

            registry = self.routing_config.get("model_registry", {})
            cost_class = registry.get(model_key or "", {}).get("cost_class")
            record_call(provenance, success=success, cost_class=cost_class)
        except Exception as e:
            logger.debug(f"llm_calls logging skipped: {e}")

    def _build_prompt(self, request: AITaskRequest) -> str:
        """Build task-specific prompt."""
        prompts = {
            TaskType.CATEGORISE: f"""Categorise this article into one of the AI Pulse themes:
Agentic Systems & DevTools
Frontier Models & Benchmarks
Hardware/Compute/LLMOps
Enterprise Strategy & ROI
Governance/Safety/Policy
AI Security & Trust
AI-Assisted Software Engineering

Article:
{request.input}

Return JSON: {{"category": "theme name"}}""",
            TaskType.SUMMARISE: f"Summarise this content:\n{request.input}",
            TaskType.EXTRACT: f"Extract key entities, metrics, and signals from:\n{request.input}",
            TaskType.PROJECT: f"Project future trends from these signals:\n{request.input}",
            TaskType.SYNTHESISE: f"Synthesise these documents:\n{request.input}",
        }
        # Tasks without a template (e.g. EVALUATE, SAGE_CHAT) pass
        # request.input through verbatim — those prompts are fully formed
        # and must not be re-wrapped.
        return prompts.get(request.task, request.input)

    def _get_schema(self, task: TaskType) -> Optional[Dict]:
        """Get JSON schema for structured output."""
        schemas = {
            TaskType.CATEGORISE: {
                "type": "object",
                "properties": {"category": {"type": "string"}},
                "required": ["category"],
            },
            TaskType.EXTRACT: {
                "type": "object",
                "properties": {
                    "entities": {"type": "array", "items": {"type": "string"}},
                    "metrics": {"type": "array", "items": {"type": "string"}},
                    "signals": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["entities", "metrics", "signals"],
            },
        }
        return schemas.get(task)

    async def execute(self, request: AITaskRequest) -> AITaskResult:
        """Execute a task with routing, retry, fallback, and provenance.

        The whole execution is wrapped in one OpenTelemetry span
        (``gateway.<task>``, exported to Langfuse when keys are configured —
        see ``tracing.py``); the span's trace id is stamped onto the result
        provenance so the durable ``llm_calls`` row joins back to its trace.
        Tracing is best-effort: any failure in the span layer is swallowed
        and the task result is returned untouched.
        """
        from .tracing import task_span, finalize_span, span_trace_id

        with task_span(request) as span:
            # The trace id is known the moment the span opens — stamp it on
            # the request BEFORE routing so every Provenance constructed
            # along the way (and the llm_calls row snapshotted from it by
            # _log_call) carries it.  Stamping after the fact would race
            # the fire-and-forget row insert.
            request.trace_id = span_trace_id(span)
            result = await self._execute_inner(request)
            try:
                finalize_span(span, request, result)
                result.provenance.trace_id = request.trace_id
            except Exception as e:
                logger.debug(f"tracing wrapper skipped: {e}")
            return result

    async def _execute_inner(self, request: AITaskRequest) -> AITaskResult:
        """Routing/retry/fallback engine (untraced internals)."""
        task = request.task
        policy = self._get_routing_policy(task)
        candidates = self._build_candidate_chain(task)
        input_tokens = request.estimated_input_tokens()

        # Pinned model: the evaluation page lets the user choose ONE judge
        # model and stick to it, so every call in an evaluation uses exactly
        # that model (scores stay comparable across runs).  Retries within
        # the model still apply; cross-model fallback does not.  An unknown
        # or unconfigured model falls back to the default routing chain with
        # a loud log rather than failing the whole task.
        preferred = getattr(request, "preferred_model", None)
        if preferred:
            if preferred in self.providers:
                if candidates != [preferred]:
                    logger.info(
                        f"[{task.value}] Pinned to model '{preferred}' "
                        f"(default chain would have been {candidates})"
                    )
                candidates = [preferred]
            else:
                logger.warning(
                    f"[{task.value}] Preferred model '{preferred}' is not "
                    f"configured; using default routing chain {candidates}"
                )

        start_time = time.time()
        last_error = None
        failure_reasons: Dict[str, str] = {}
        fallback_used = False
        fallback_from = None
        attempts = 0

        for model_key in candidates:
            if not self._is_healthy(model_key):
                h = self.health.get(model_key)
                detail = (
                    f"{h.consecutive_failures} consecutive failures"
                    if h
                    else "no health record"
                )
                msg = (
                    f"[{task.value}] Skipping '{model_key}': marked unavailable "
                    f"({detail}); auto-resets {self.health_reset_seconds:.0f}s "
                    f"after the last failure"
                )
                # Make primary skips loud — this is why qwen3.8-flash silently
                # stops being used once it latches off.
                if model_key == policy.get("primary"):
                    logger.warning(msg)
                else:
                    logger.info(msg)
                continue

            # Embedding batches are not one context: each text is embedded
            # independently and providers cap tokens PER TEXT (bge-base:
            # 512).  Applying the batch's summed estimate to a per-text
            # window would skip every normal 50-article batch, so embedding
            # tasks bypass context-fit entirely.
            if request.task is not TaskType.EMBEDDING and not self._check_context_fit(
                model_key, input_tokens
            ):
                logger.debug(
                    f"Skipping {model_key}: input {input_tokens} tokens exceeds context budget"
                )
                continue

            provider = self.providers[model_key]
            max_attempts = 2

            for attempt in range(max_attempts):
                attempts += 1
                try:
                    result, usage = await self._execute_with_validation(
                        provider, request, model_key
                    )

                    # Success
                    self._record_success(model_key)
                    health = self.health[model_key]
                    provenance = Provenance(
                        task=task.value,
                        method="llm",
                        provider=health.provider,
                        model=health.model,
                        latency_ms=int((time.time() - start_time) * 1000),
                        attempts=attempts,
                        fallback_used=fallback_used,
                        fallback_from=fallback_from,
                        validation=ValidationResult(status="valid"),
                        correlation_id=request.correlation_id,
                        tokens_in=(usage or {}).get("input_tokens"),
                        tokens_out=(usage or {}).get("output_tokens"),
                        trace_id=getattr(request, "trace_id", None),
                        failure_reasons=failure_reasons,
                    )
                    self._log_call(provenance, success=True, model_key=model_key)
                    return AITaskResult.success(result, provenance)

                except Exception as e:
                    error_type = self._classify_error(e)
                    last_error = e
                    failure_reasons[model_key] = (
                        f"{error_type.value}: {str(e)[:300]}"
                    )

                    if error_type == ErrorType.RETRYABLE and attempt < max_attempts - 1:
                        await asyncio.sleep(2 ** attempt)  # exponential backoff
                        continue

                    if error_type in (ErrorType.RETRYABLE, ErrorType.OUTPUT_FAILURE):
                        # Try next model in fallback chain
                        self._record_failure(model_key)
                        logger.warning(
                            f"[{task.value}] '{model_key}' failed after "
                            f"{attempt + 1} attempt(s) ({error_type.value}): {e} "
                            f"— falling back to next model in chain"
                        )
                        if not fallback_used:
                            fallback_from = model_key
                        fallback_used = True
                        break

                    # Non-retryable - don't try other models
                    self._record_failure(model_key)
                    logger.warning(
                        f"[{task.value}] '{model_key}' failed with "
                        f"non-retryable error ({error_type.value}): {e}"
                    )
                    break

        # All LLMs failed - deterministic fallback
        if policy.get("deterministic_fallback", False) and request.allow_deterministic_fallback:
            return await self._deterministic_fallback(request, last_error, fallback_used, fallback_from, start_time)

        # Complete failure
        logger.error(
            "[%s] All LLM candidates failed: %s",
            task.value,
            failure_reasons or last_error,
        )
        provenance = Provenance(
            task=task.value,
            method="failed",
            latency_ms=int((time.time() - start_time) * 1000),
            attempts=attempts,
            fallback_used=fallback_used,
            fallback_from=fallback_from,
            correlation_id=request.correlation_id,
            error=str(last_error),
            failure_reasons=failure_reasons,
            trace_id=getattr(request, "trace_id", None),
        )
        self._log_call(provenance, success=False, model_key=None)
        return AITaskResult.failure(str(last_error), provenance)

    async def _execute_with_validation(
        self, provider: ProviderAdapter, request: AITaskRequest, model_key: str
    ) -> Any:
        # Embeddings skip the prompt/schema machinery entirely: there is no
        # prompt to template and no JSON schema to validate, only a batch of
        # texts in ``request.embed_inputs``.  The shared health/retry/usage/
        # provenance wiring in ``_execute_inner`` still applies — only the
        # provider call + return shape differ here.
        if request.task is TaskType.EMBEDDING:
            response = await provider.embed(
                request.embed_inputs or [],
                dimensions=request.embedding_dimensions,
            )
            return response.get("vectors", []), response.get("usage")

        prompt = self._build_prompt(request)
        schema = self._get_schema(request.task)

        if schema and request.schema:
            # Merge with request schema
            schema = {**schema, **request.schema}

        gen_kwargs = {
            "temperature": getattr(request, "temperature", 0.3),
            "max_tokens": getattr(request, "max_tokens", 2000),
        }

        if schema:
            response = await provider.generate_structured(prompt, schema, **gen_kwargs)
            data = json.loads(response.get("json", response.get("text", "{}")))
        else:
            response = await provider.generate(prompt, **gen_kwargs)
            data = response.get("text", "")

        # Validate against schema if provided
        if schema:
            jsonschema.validate(data, schema)

        # Token usage as reported by the provider (None for providers /
        # calls that don't report it) — surfaced onto Provenance by execute().
        usage = response.get("usage")
        return data, usage

    async def _deterministic_fallback(
        self,
        request: AITaskRequest,
        error: Exception,
        fallback_used: bool,
        fallback_from: Optional[str],
        start_time: float,
    ) -> AITaskResult:
        """Execute deterministic fallback based on task type."""
        task = request.task
        logger.warning(
            f"[{task.value}] All LLM candidates failed (last error: {error}); "
            f"using deterministic fallback"
        )

        if task in (TaskType.SUMMARISE, TaskType.SYNTHESISE):
            # Use the proper non-LLM summariser (LexRank + Luhn) instead of
            # the crude extractive_summarise that operates on raw prompt text.
            from core.non_llm_summariser import extractive_summarise_from_text
            result = extractive_summarise_from_text(request.input)
        elif task == TaskType.CATEGORISE:
            result = rule_categorise(request.input)
        elif task == TaskType.EXTRACT:
            result = keyword_extract(request.input)
        elif task == TaskType.PROJECT:
            # Try to extract numeric series from input
            import re
            numbers = [float(n) for n in re.findall(r"\d+\.?\d*", request.input)]
            result = statistical_projection(numbers) if numbers else {"trend": "unknown", "method": "deterministic"}
        else:
            result = {"error": "No deterministic fallback available", "original_error": str(error)}

        provenance = Provenance(
            task=task.value,
            method="deterministic",
            provider=None,
            model=None,
            latency_ms=int((time.time() - start_time) * 1000),
            attempts=1,
            fallback_used=fallback_used,
            fallback_from=fallback_from,
            correlation_id=request.correlation_id,
            error=f"LLM failed: {error}; used deterministic fallback",
            trace_id=getattr(request, "trace_id", None),
        )
        self._log_call(provenance, success=True, model_key=None)
        return AITaskResult.success(result, provenance)

    async def health_check_all(self) -> Dict[str, Dict]:
        """Check health of all providers.

        A healthy probe also clears latched failure state, so a model marked
        'unavailable' recovers as soon as it responds again — no process
        restart needed.
        """
        results = {}
        for name, provider in self.providers.items():
            result = await provider.health_check()
            results[name] = result
            if result.get("healthy"):
                self._record_success(name)
        return results

    def get_model_info(self) -> Dict[str, Dict]:
        """Get capabilities of all registered models."""
        return {name: p.get_capabilities() for name, p in self.providers.items()}


# Global gateway instance
_gateway: Optional[ModelGateway] = None


def get_gateway() -> ModelGateway:
    """Get or create the global ModelGateway instance."""
    global _gateway
    if _gateway is None:
        _gateway = ModelGateway()
    return _gateway