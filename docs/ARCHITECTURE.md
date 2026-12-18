# AI Pulse Architecture

## Data Pipeline

`fetcher` → `classifier` → `summariser` → `history_manager` → (optional) `supabase_client`.
Runs synchronously on first run or in a background daemon thread via `core/bg_refresher.py`
(singleton `BackgroundRefresher`). After persistence, four best-effort steps run:
article embedding (Phase 3, only when a run was saved), **full-text acquisition**
(Phase 10.1 — `core/content_extractor.py`, on every run, bounded by
`content_backfill_limit`; stores the extracted body on `articles.content_text`
and marks `summary_only` / `failed` / `skipped` honestly), **passage chunking**
(Phase 10.2 — `core/chunker.py`, 4.7 in the ingest hook, bounded by
`chunk_backfill_limit`; slices new full-text articles into sentence-boundary
passages on `article_chunks` and embeds them best-effort), **story clustering**
(Phase 12.1 — `core/story_clusterer.py`, hook 4.8: incremental centroid
assignment of newly embedded articles into `stories`, bounded by
`story_assign_limit`, plus the due-checked HDBSCAN recluster — merge-only and
reversible), and the monthly-synthesis due-check (Phase 6.1, on **every**
pipeline run — month rollover must not be skipped when no new articles
arrived). None can fail the run.

Phase 10.1 also ships `backfill_content.py` (resumable backlog drain) and
`eval_content_extraction.py` (per-source extraction-yield spike). Extraction is
polite by default: per-host delay, robots.txt checks, capped downloads. Phase
10.2 ships `backfill_chunks.py` (`--embed-only`, `--reembed`,
`--include-all-sources`) and `v_chunk_backlog`. Consumers should read
`COALESCE(content_text, summary)` so pre-extraction and `summary_only` rows keep
working.

### Evidence depth (Phases 10.1–10.2)

- **10.1 — full text.** `content_status` is the explicit state machine: `full`
  (body ≥ `content_min_chars`), `summary_only` (page fetched, no usable body),
  `failed` (retryable under `content_max_attempts`), `skipped` (robots,
  non-HTML, bad URL — terminal). The database is the backfill cursor
  (`get_articles_for_content_backfill`), so an interrupted drain resumes with no
  cursor file. Final archive: 6,974 full / 112 summary_only / 314 failed.
- **10.2 — passages.** `core/chunker.py` is dependency-free (trafilatura 2.x
  ships no sentence splitter): split at sentence boundaries, pack to 400–800
  tokens, carry ~12% sentence overlap, cap at 20 chunks/article. Each chunk
  stores exact `start_char`/`end_char` offsets into `content_text`, a
  `context_prefix` (title · source · date · theme · nearest heading), and a
  `halfvec(768)` embedding. The embed input is *derived*
  (`compose_chunk_embed_text` = prefix + head, ~1,500 chars) because the
  Cloudflare route caps input at 512 tokens per text; the full text stays
  stored for retrieval and citations.
- **Storage gate.** Source tiering (`chunk_skip_sources`: five
  syndication-heavy outlets keep their article-level teaser vector), no stored
  `embed_text`, and **no HNSW index yet** keep the 12-month projection inside
  ≤300 MB. Retrieval will use exact-ranked scans (perfect recall, ~10–20 ms
  below ~50k rows) until Phase 10.3 measures the real need.
- **Not wired into retrieval yet.** Sage and the summariser still read
  article-level evidence; Phase 10.3 switches retrieval to passages, carries
  `chunk_id` + offsets into citations, and lets the UI highlight the supporting
  span. Kill switches: `CHUNKING_ENABLED=false` (chunking + chunk embedding) and
  `CHUNK_EMBEDDING_ENABLED=false` (embedding only).

### News structure (Phase 12.1 — `core/story_clusterer.py`)

Articles are grouped into **stories** (`stories` + `articles.story_id`,
migration 25) on the existing article-level teaser embeddings — one
comparable 768-dim Cloudflare BGE space. Incremental assignment processes the
`get_unassigned_articles` backlog **chronologically** (the ±72h window
semantics require it): nearest active story centroid at cosine ≥
`story_match_threshold` (0.78) joins the story, else a new one is founded.
**Anti-runaway guards (migration 26, 2026-12-18 fix loop):** a story stops
accepting members once it is older than `story_max_span_days` (14) at the
incoming article's run_date, and accepts at most `story_max_per_source` (10)
articles from one source — the first backfill let a daily newsletter chain
into a 1,123-article centroid-drift black hole; `backfill_stories.py
--repair` dissolves violators back into the backlog for guarded reassignment.
Centroids are exact AVGs of member embeddings, recomputed in SQL on every
attach/merge/detach (`refresh_story_stats`). The nightly recluster
(`scikit-learn` HDBSCAN, cosine metric, due-checked via
`app_settings.story_recluster_state`) proposes **merges only** with stable id
mapping (union-find over co-clustered stories; dominant story keeps its id);
every merge is logged in `story_merges` and reversible (`unmerge_story`), and
wrong members can be detached back into the backlog. Stories are a grouping
layer — the article stays the citation unit. Kill switch:
`story_clustering_enabled`; knobs: `get_story_settings()`. Manual drain:
`python backfill_stories.py`. Gate + eval: `core/story_eval.py` (100
hand-labelled pairs, precision/recall ≥0.85). UI: `pages/13_Stories.py`.
Full schema/RPC reference: [SUPABASE.md](SUPABASE.md#stories-phase-121--news-structure).

## Classification Modes

The classifier supports two modes, controlled from the **Quality Evaluation → 🧭 Classification Mode** tab (`config/custom_settings.json`):

- **Hybrid (default):** Runs the full 4-pass waterfall (keywords → TF-IDF → LLM → heuristic). Used when you expect some articles to need LLM disambiguation.
- **Deterministic:** Skips classifier gate 3 (LLM). Articles that miss keywords and TF-IDF go straight to the heuristic fallback. Ideal once keyword coverage is mature — gate stats are persisted and the UI suggests switching when classifier gate 3 catches fewer than 5% of articles for 5 consecutive runs.

```
Hybrid:       Keywords → TF-IDF → LLM (Gateway) → Heuristic
Deterministic: Keywords → TF-IDF → Heuristic
```

### The 4-pass waterfall (`core/classifier.py`)

These four passes are **classifier gates** — routing stages, not quality verdicts. They are unrelated to the Sage **evaluation gates** (`--eval-gate*`). See [EVALUATION.md](EVALUATION.md) for the vocabulary and the full gate inventory.

1. `gate_1_keyword` — weighted keyword matching (integer weights 1–3 in `config/themes.py`,
   highest score wins).
2. `gate_2_tfidf` — TF-IDF cosine similarity against synthetic theme documents
   (`core/tfidf_classifier.py`, zero-dependency, sub-millisecond).
3. `gate_3_llm` — LLM classification through the Model Gateway (fallback + provenance).
   Before querying the gateway, a cross-run classification cache
   (`core/classification_cache.py`, keyed by content_hash — Supabase `articles` table
   lookup + `data/classification_cache.json` local mirror) reuses themes assigned in
   previous runs; cache hits are tallied in `gate_3_cache_hits` and cached themes missing
   from the current `THEMES` registry fall through to the LLM.
4. `gate_4_heuristic` — `find_closest_theme()` relaxed soft match.

Classifier-gate counts are exposed via `get_latest_gate_stats()` (keys `gate_1_keyword` …
`gate_4_heuristic`, plus `gate_3_cache_hits`) and surfaced in the UI.

Theme keywords are weighted dicts — higher weight = stronger signal for both classifier gate 1 and
TF-IDF synthetic documents. Edit `config/themes.py` to retrain the classifier.

## System Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                        AI Pulse App                              │
├─────────────────────────────────────────────────────────────────┤
│  Pages                                                           │
│  ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌────────┐│
│  │ Overview │ │ Deep Dive│ │ Keyword │ │ Sources  │ │ Memory ││
│  │  (Home)  │ │          │ │ Analysis│ │          │ │  Wiki  ││
│  └──────────┘ └──────────┘ └──────────┘ └──────────┘ └────────┘│
│  ┌──────────────────┐ ┌──────────────────────────────────────┐ │
│  │  Trend Analytics │ │       Quality Evaluation             │ │
│  │  (cross-run)     │ │  (LLM-as-judge, weekly cadence,      │ │
│  │                  │ │   live progress, Supabase-backed)    │ │
│  └──────────────────┘ └──────────────────────────────────────┘ │
│  ┌────────────────────────────────────────────────────────────┐ │
│  │  Feedback & Feature Requests — submit features/bugs;       │ │
│  │  user_feedback table, SDD prompts, status tracker.         │ │
│  └────────────────────────────────────────────────────────────┘ │
│  ┌────────────────────────────────────────────────────────────┐ │
│  │  Sage · Eval Sets · Dev Blog · Product Roadmap             │ │
│  │  analyst chat, eval registry, journal, aggregated plan     │ │
│  └────────────────────────────────────────────────────────────┘ │
├─────────────────────────────────────────────────────────────────┤
│  Core Intelligence Layer                                         │
│  • AI Gateway    (multi-model routing, fallback chains, health   │
│                   tracking, deterministic fallback, provenance;  │
│                   Qwen Cloud primary for summarise/synthesise/  │
│                   project, Gemini fallback)                       │
│  • Fetcher       (concurrent RSS + web scraping)                 │
│  • Classifier    (4-pass waterfall: keywords → TF-IDF → optional │
│                   LLM → soft-match; gate counters tracked;        │
│                   hybrid/deterministic mode)                      │
│  • TF-IDF Classifier (cosine-similarity fallback for gate 2)     │
│  • Summariser    (gateway synthesis with memory-injection        │
│                   + provenance; non-LLM extractive fallback)     │
│  • Non-LLM Summariser (extractive LexRank/Luhn fallback)         │
│  • Provenance    (chip renderer + banner stripper)               │
│  • History Mgr   (JSON + Markdown + Supabase persistence)        │
│  • Cache         (st.cache_data 12h TTL + .cache/ disk JSON)     │
│  • BG Refresher  (daemon thread, non-blocking pipeline)          │
│  • Content Extractor (Phase 10.1 — trafilatura/readability full  │
│                   text; polite per-host fetch + robots)          │
│  • Chunker       (Phase 10.2 — sentence-boundary passages;       │
│                   context prefixes; embeddings via gateway)      │
│  • Embedding     (Phase 3 — article + passage vectors through    │
│                   the gateway's EMBEDDING task)                  │
│  • Story Clusterer (Phase 12.1 — incremental centroid assignment │
│                   + nightly HDBSCAN merge recluster; reversible) │
│  • Hybrid Retrieval (Phase 5 — FTS + pgvector, RRF fusion,       │
│                   temporal bounds and gate-tuned decay)          │
│  • Sage Pipeline (Phase 7 — Scout → Analyst → Fact-Checker;      │
│                   deep mode, traced end to end)                  │
│  • Sage Conversations (Phase 9 — bounded memory, follow-up       │
│                   condensation, scope-faithful threads)          │
│  • Shared Sidebar (consistency across all pages)               │
│  • LLM Client    (legacy Qwen Cloud wrapper — quota flags with    │
│                   self-healing probe, backoff retries, LLM_DEBUG) │
│  • Gemini Client (on-demand Google Gemini synthesis + fallback)  │
│  • Sage Agent    (Sage page chat — chronological citations;      │
│                   routed through the Model Gateway `sage_chat`   │
│                   policy: fallback chain + provenance caption)   │
│  • Evaluator     (3 LLM-as-judge + 4 deterministic, weekly run)  │
│  • Quality Schema (Supabase table for evaluator results)         │
│  • Design System (shared CSS tokens for visual consistency)      │
├─────────────────────────────────────────────────────────────────┤
│  Configuration Layer                                             │
│  • config/settings.py   (Qwen endpoint, model, lookback, TTL)    │
│  • config/themes.py     (8 weighted-keyword theme dicts)         │
│  • config/sources.py    (RSS feeds + web-scrape registry)        │
└─────────────────────────────────────────────────────────────────┘
```

## Dual-Engine Summarization Architecture

```mermaid
flowchart TD
    subgraph Ingestion ["1. Ingestion & Categorization"]
        RSS["RSS Feeds & Web Scrapers"] --> Ingest["Raw Articles (250+)"]
        Ingest --> Classifier["4-Pass Waterfall Classifier\n(Keywords → TF-IDF → LLM → Soft Match)"]
        Classifier --> Themed["7 Strategic Themes"]
    end

    subgraph Summariser ["2. Dual-Engine Summariser Pipeline"]
        Themed --> ModeCheck{"Engine Mode"}

        ModeCheck -- "LLM Synthesis (Default)" --> Gateway["Model Gateway\n(routing, health, retries, context-fit)"]
        Gateway --> Qwen["Qwen Cloud models\n(primary for summarise/synthesise/project/sage_chat)"]
        Gateway --> Gemini["Google Gemini models\n(fallback for summarise/synthesise/project/sage_chat; primary for categorise/extract/evaluate)"]
        Qwen -- "Success" --> StructOut["Structured 5-Section Brief\n+ Provenance chip"]
        Gemini -- "Success" --> StructOut
        Qwen -- "Timeout / errors" --> Gemini
        Gemini -- "All LLMs failed" --> NonLLMFallback["⚡ Non-LLM Extractive Engine"]

        ModeCheck -- "Non-LLM Extractive Only" --> NonLLMFallback

        subgraph NonLLMEngine ["Non-LLM Extractive Engine (< 50ms, 0-Cost, 100% Faithful)"]
            NonLLMFallback --> LexRank["LexRank Graph Centrality\n(Cosine Vector Similarity Matrix)"]
            NonLLMFallback --> Luhn["Luhn Keyword Cluster Scoring\n(Domain Engineering Density)"]
            NonLLMFallback --> Keyphrase["NLU n-Gram Keyphrase Extraction\n(Unigram + Bigram Watchlist)"]

            LexRank --> Signal["The Signal (what_is_happening)"]
            Luhn --> TechTradeoffs["Engineering Tradeoffs & Product Impact"]
            Keyphrase --> Watchlist["Actionable Watchlist"]
        end
    end

    subgraph Storage ["3. Memory Wiki & Cloud Persistence"]
        StructOut --> Wiki["Memory Wiki & Supabase\n(theme_summaries + generation_source)"]
        Signal --> Wiki
        TechTradeoffs --> Wiki
        Watchlist --> Wiki
    end
```

## Routing Policies

The gateway routes each task type to a primary model with an ordered fallback chain:

| Task | Primary | Fallback 1 | Fallback 2 | Fallback 3 | Deterministic |
|---|---|---|---|---|---|
| categorise | deepseek-v4.1-flash | qwen3.8-flash | gemini-3.8-flash | — | Yes |
| extract | deepseek-v4.1-flash | qwen3.8-flash | gemini-3.8-flash | — | Yes |
| summarise | qwen3.8-flash | gemini-3.6-flash | gemini-3.8-flash | — | Yes |
| synthesise | qwen3.8-flash | gemini-3.6-flash | gemini-3.8-flash | — | Yes |
| project | qwen3.8-flash | gemini-3.6-flash | gemini-3.8-flash | — | Yes |
| evaluate | deepseek-v4.1-flash | qwen3.8-flash | gemini-3.8-flash | — | No |
| sage_chat | qwen3.8-flash | gemini-3.6-flash | gemini-3.8-flash | — | No |
| embedding | gemini-embedding-001 (default) / cloudflare-bge-base-en-v1.5 | — | — | — | No |

> **Judge/mechanical-model swap (2026-12-17):** `gemini-3.5-flash-lite`
> was the primary for categorise/extract/evaluate. When the Gemini free
> tier's quota was exhausted, those primaries moved to
> **`deepseek-v4.1-flash`** (served by the same QwenCloud OpenAI-compatible
> endpoint, `enable_thinking` off), with `qwen3.8-flash` as the first
> fallback and `gemini-3.8-flash` last. On the 11.2 v9 calibration judge
> prompt, DeepSeek tracked the calibrated Qwen scores (n07: 3/3/4 vs
> Qwen 3/2/4; m04: 4/5/4 vs 4/5/5) at ~1.3s vs ~2.4s, while
> `deepseek-v4-flash-0731` was too lenient (5/5/5 on n07) and is not used.
> The 11.2 human calibration was measured with `qwen3.8-flash`; the
> evaluate chain keeps Qwen as the first fallback for that reason.
> `gemini-3.5-flash-lite` remains registered (and selectable on the
> Quality Evaluation page) but no task routes to it.

> **Embedding provider note (2026-11):** two embedding routes are registered —
> `gemini-embedding-001` (default) and **Option A — Cloudflare Workers AI**
> (`@cf/baai/bge-base-en-v1.5`, adapter landed in
> `core/ai_gateway/providers/cloudflare.py`). `EMBEDDING_PROVIDER` selects the primary;
> credentials alone do not switch it. Both are 768-dim, but their vectors are **not
> comparable**, so the `embedding` fallback chain stays empty — keep it empty unless a
> fallback serves the *same* model. Embedding tasks bypass whole-batch context-fit because
> provider caps (e.g. Cloudflare's 512) apply per text, not per batch. **Migration completed
> 2026-11-10:** the live index is 6,304/6,304 articles, 100% `@cf/baai/bge-base-en-v1.5`,
> backlog 0; retrieval gate Recall@10 = 0.833. The code default remains `gemini` for fresh
> installs — this deployment sets `EMBEDDING_PROVIDER=cloudflare`.

#### Embedding provider fallbacks (retained for Option A limits)

Keep these two options documented so a Cloudflare limitation can be handled without
re-discovering the design. Both are 768-dim, so **neither needs a schema/RPC/HNSW
migration**; they differ in whether the stored vectors remain valid.

| Option | Model | Dims | Same vector space as A? | Switch cost | Use when |
|---|---|---|---|---|---|
| **B — Jina AI** | `jina-embeddings-v5-omni-nano` | 768 | **No** (different weights) | Full re-embed of every row | Cloudflare quota/latency persists; or multilingual / long-context quality becomes a requirement |
| **C — Render self-hosted** | `BAAI/bge-base-en-v1.5` via `fastembed` (ONNX) | 768 | **Yes** (identical weights to A) | New service + routing change; **no re-embed** | First fallback for Cloudflare daily-quota, rate-limit, latency, outage, or terms/pricing limits |

**Why C precedes B as a fallback:** A and C serve the *same model*, so their vectors share a
space — switching is a gateway routing change, and existing embeddings stay valid. B serves
different weights, so switching to Jina requires re-embedding the whole table (same workflow
as the Gemini→Cloudflare migration). B is the better choice only when its longer context or
multilingual quality is the actual driver, not a generic quota fallback.

Trigger metrics and thresholds (quota headroom, error rate, p95 latency, backlog, model
uniformity, hit-rate regression) are in [Future.md Phase 3.6](../Future.md#phase-3--embedding-pipeline-dense-half-of-pillar-a).
Implementation details for both fallbacks — including the Render Docker/`render.yaml`
reference — are in [docs/EMBEDDING_PROVIDERS.md](EMBEDDING_PROVIDERS.md) §3–4.

All providers have per-request timeouts:
- **Gemini:** 30s default (configurable via `GEMINI_REQUEST_TIMEOUT`), enforced as a
  **hard wall-clock deadline** (`_await_with_deadline`: `asyncio.wait` + abandon on
  timeout). Plain `asyncio.wait_for` proved insufficient: it awaits the cancelled
  task's completion, and the SDK's tenacity/aiohttp retry loop defers
  `CancelledError` during DNS-executor resolution — observed as 12–139 minute
  "successful" fallbacks. The SDK is additionally bounded at construction:
  `HttpOptions.timeout` (**milliseconds** — the SDK divides by 1000; passing
  seconds silently means a 30 ms timeout) and `HttpRetryOptions(attempts=2,
  max_delay=2s)` so connection/DNS failures cannot back off for minutes.
- **Qwen Cloud:** 180s default (configurable via `QWEN_REQUEST_TIMEOUT`) — large summary prompts can exceed 60s under load, which used to trip premature fallbacks

When a provider times out or fails, the gateway classifies the error (retryable vs non-retryable), records the failure for health tracking, and moves to the next model in the chain (each fallback logs a WARNING naming the failed model and error). Health latches: 3 consecutive failures → degraded, 5 → unavailable. An unavailable model is not skipped forever — a circuit-breaker auto-reset retries it in half-open state after a cooldown (`GATEWAY_HEALTH_RESET_SECONDS`, default 300s), and a successful `health_check_all()` probe clears the latch immediately. If all LLMs fail, the deterministic fallback uses `extractive_summarise_from_text()` for SUMMARISE/SYNTHESISE tasks and rule-based extraction for CATEGORISE/EXTRACT.

## Model Gateway Internals (`core/ai_gateway/`)

The Model Gateway is the central LLM abstraction. **New LLM work should go through the
gateway** (`get_gateway().execute(AITaskRequest(...))`), not raw clients. The legacy
`_get_llm()` module-level `LLMClient` singletons (`threading.Semaphore(3)`) remain in
classifier/summariser only for backward compatibility and quota state.

- `contracts.py` — `TaskType` (categorise / extract / summarise / synthesise / project /
  evaluate / sage_chat / embedding), `AITaskRequest`, `AITaskResult`, `ErrorType` (retryable / non_retryable /
  output_failure), and `Provenance` (provider, model, latency, attempts, fallback chain,
  correlation id, provider-reported `tokens_in`/`tokens_out`). `EVALUATE` is the LLM-as-judge task (core/evaluator.py
  `GatewayJudgeLLM` adapter): Gemini-first routing, verbatim prompts (no template
  wrapping), no output schema, and `deterministic_fallback: False` — a rule-based judge
  verdict is meaningless, so failures surface and samples are excluded. `SAGE_CHAT`
  (core/sage_agent.py) follows the same verbatim-prompt contract for the Sage
  conversational agent: Qwen Cloud-primary routing (qwen3.8-flash), Gemini
  fallbacks, and `deterministic_fallback: False` — a rule-based stand-in for Sage's
  persona would fabricate an "analysis", so total failure surfaces as a friendly
  notice string. `EMBEDDING` (Phase 3, `core/embedding.py`) carries a batch of texts in
  `AITaskRequest.embed_inputs` (the `input` string stays empty), runs
  `ProviderAdapter.embed()` instead of the prompt/schema path, and pins
  `embedding_dimensions` (768) to match the `vector(768)` column — no template, no schema, and
  `deterministic_fallback: False`, so a failed batch is skipped rather than written as
  garbage vectors. Two embedding-only models are registered
  (`gemini-embedding-001` default, `cloudflare-bge-base-en-v1.5` when
  `EMBEDDING_PROVIDER=cloudflare`), with an empty fallback chain because vectors from
  different models are not comparable. Provider options are in
  [docs/EMBEDDING_PROVIDERS.md](EMBEDDING_PROVIDERS.md).
- `gateway.py` — `ModelGateway` singleton via `get_gateway()`. Holds a **model registry +
  per-task routing policies** (primary + ordered fallback chain: Gemini flash models +
  Qwen Cloud models for generation, plus the selected embedding-only model). Per-model
  health tracking (3 consecutive failures →
  degraded, 5 → unavailable, with the circuit-breaker auto-reset described above),
  context-fit check (input must fit ~60% of the model's window; **bypassed for
  `EMBEDDING`**, whose provider caps apply per text rather than to the batch sum),
  exponential-backoff
  retries, JSON-schema validation, WARNING-level logs on every fallback transition, and a
  final **deterministic fallback** when all LLMs fail. Qwen Cloud request timeout defaults to
  180s (`QWEN_REQUEST_TIMEOUT`) because large prompts can exceed 60s under load.
- `providers/` — `GeminiProvider`, `QwenCloudProvider` and `CloudflareProvider` async
  adapters behind `ProviderAdapter`. `GeminiProvider` implements `embed()` (Phase 3) calling
  `models.embed_content` with `output_dimensionality=768` against `gemini-embedding-001`;
  `CloudflareProvider` implements `embed()` against Cloudflare Workers AI's
  OpenAI-compatible endpoint (`@cf/baai/bge-base-en-v1.5`, 768 dims) and rejects partial or
  malformed batches. Both are embedding-only where applicable — generation methods raise
  `NotImplementedError`. `QwenCloudProvider` calls QwenCloud's OpenAI-compatible
  `/chat/completions` endpoint and does not implement `embed()`. It sends
  `enable_thinking: false` by default: qwen3.8-flash is a hybrid model whose
  hidden reasoning added ~10k output tokens and 150s+ latency on a 32k-char
  Sage prompt, which tripped the gateway timeout. Set
  `QwenCloudProvider(enable_thinking=True)` only for tasks that need it. Vetted free hosted
  alternatives and the adapter contract are in
  [docs/EMBEDDING_PROVIDERS.md](EMBEDDING_PROVIDERS.md).
- `deterministic.py` — zero-LLM fallbacks: `rule_categorise`, `extractive_summarise`,
  `keyword_extract`, `statistical_projection`.
- `tracing.py` — one OpenTelemetry span per gateway execution (`execute()` wraps
  `_execute_inner()`), exported OTLP to Langfuse Cloud via a `BatchSpanProcessor`
  background thread. Span attributes follow the Langfuse OTel mapping (`gen_ai.*`
  semantic conventions for model/usage, `langfuse.observation.*` for
  input/output/metadata) so LLM calls render as generations; traced text is capped
  (~2000 chars) to keep Hobby-tier unit usage flat. **Env-gated**: no
  `LANGFUSE_PUBLIC_KEY`/`LANGFUSE_SECRET_KEY` (or missing `opentelemetry-*` packages)
  → silent no-op, `Provenance.trace_id` stays `None`. See docs/CONFIGURATION.md.
- `call_log.py` — durable observability mirror: every completed gateway execution
  (LLM success, deterministic fallback, total failure) is appended to the Supabase
  `llm_calls` table (migration: `supabase/migrations/11_llm_calls.sql`) on a fire-and-forget
  daemon thread, availability-gated so offline runs and tests stay quiet. This is the
  project's token/cost accounting — free-tier trace backends only retain ~30 days, so
  `llm_calls` is the permanent record upgrade decisions are made from. `trace_id`
  (32-char OTel hex) links each row back to its Langfuse trace when tracing is on.
- Callers: `core/classifier.py` (pass 3), `core/summariser.py`, `core/evaluator.py`
  (`GatewayJudgeLLM`), `core/sage_agent.py` (`chat_with_sage`), and `core/embedding.py`
  (embeddings) call `get_gateway().execute(AITaskRequest(...))` inside
  `asyncio.run(...)`.

## Dual-Engine Summarization Detail

### 1. Gateway LLM synthesis (`generate_theme_summary_gateway`)

- A structured 5-section intelligence brief: **What Is Happening / Engineering Tradeoffs /
  Product Impact / Actionable Watchlist / Strategic Further Reading**, with length
  instructions scaled to article count.
- Articles are relevance-ranked (`_rank_articles_by_relevance`) and truncated to a char
  budget derived from the primary model's context window (`QWEN_NUM_CTX`).
- **Fair drain (Phase 4.3):** the ranking score adds `aging_boost_per_run × times_seen`
  (param via `get_summariser_settings()`, default 2.0, 0 disables) so long-waiting
  backlog articles outrank fresh ones and drain inside the fetch window. The counter
  lives in `articles.times_seen` (Supabase, `record_article_seen` RPC) with a local
  JSON fallback (`core/processed_articles.py`: `get_times_seen` / `record_run_seen`);
  the orchestrator advances it per run (+1 waiting, reset 0 included) and records
  `waiting_hashes` = unprocessed − surfaced on each summary. At persistence,
  `history_manager._record_aged_out()` diffs the previous run's waiting set against
  the current classified set and records departed articles as `aged_out_articles`
  (title/source/link/hash/last_seen) in history.json + `generation_log`, surfaced by
  the History page's 🍂 expander — the backlog drains or is explicitly recorded,
  never silently lost.
- **Budget-aware capacity (Phase 4.4):** the flat `MAX_ARTICLES_PER_SUMMARY = 12`
  is retired from the run pipeline (constant kept for legacy importers).
  Selection ranks up to `max_articles_per_summary` (default 50, via
  `get_summariser_settings()`), then `split_articles_for_prompt` fills ranked
  articles to the char budget (`QWEN_NUM_CTX × 3 × 0.6` = 1.8M chars on the Qwen
  1M window) — the ceiling, not the context window, is the binding constraint.
  Per-article summary truncation inside each prompt block is
  `article_summary_chars` (default 300). The on-demand Gemini Deep Dive path
  keeps its separate 75-article cap / 45k-char budget.
- **Chunked overflow / map-reduce (Phase 4.5):** when a theme's unprocessed pool
  exceeds the ceiling, `generate_theme_summary_mapreduce` splits the ranked pool
  into batches of `mapreduce_batch_size` (default 12 — the size where the 4.4
  gate measured ~93% article naming), runs each batch through the normal gateway
  brief with bounded concurrency (semaphore 3), then one REDUCE gateway call
  merges the intermediates into the 5-section brief under a preserve-every-name
  mandate (section-1 word target scales with batch count, capped 600). Reduce
  failure degrades to `_merge_intermediates_deterministic` (concatenated batch
  sections, deduped further reading) — names survive, nothing silent.
  `included` = union of batch-fed hashes (ledger-truthful); cost bounded by
  `mapreduce_max_batches` (default 8), beyond which articles wait via 4.3 aging.
  `_generation_log.mapreduce` records batch count/size and reduce source;
  fallback source token `extractive:mapreduce_merge`.
- **Prioritisation refinements (Phase 4.6):** four ranking signals in
  `_rank_articles_by_relevance`, each a `get_summariser_settings()` knob (0
  disables): `recency_weight` (1.0 — linear decay to 0 at `DAYS_LOOKBACK`, also
  the first tie-break), `source_diversity_penalty` (1.5 — greedy per-source
  diminishing penalty, the extractive engine's diversity pattern),
  `near_duplicate_penalty`/`near_duplicate_threshold` (4.0 / 0.8 — title-token
  Jaccard demotion of syndicated copies, never dropped), and
  `gate_confidence_weight` (0.5 — classification-gate bonus; neutral for
  Supabase-restored articles, which carry no `gate`). All off + aging 0 = legacy
  relevance order. Deterministic gate: `eval_ranking_gate.py`.
- Themes whose article hashes were all seen before are skipped (`gateway:skipped`) —
  summaries are skipped entirely when article content hashes are unchanged
  (`get_articles_hash()` / `_get_existing_article_hashes()`).
- Prior-run memory is injected via `get_recent_context()` so briefs report evolutions,
  not static updates.

### 2. Non-LLM extractive engine (`core/non_llm_summariser.py`)

LexRank graph centrality + Luhn keyword-cluster scoring + n-gram keyphrase extraction;
<50ms, zero-cost, 100% extractive. Used when the gateway fails completely, and forced when
the user selects "⚡ Non-LLM Extractive Only" (`st.session_state.summariser_mode`).

### 3. On-demand Gemini Deep Dive

`generate_gemini_theme_summary` + `core/gemini_client.py` — per-theme Deep Dive
re-summarisation with up to `MAX_ARTICLES_PER_GEMINI_SUMMARY` (75) articles; on HTTP 429
the UI suggests switching to another model from `GEMINI_AVAILABLE_MODELS`.

### Provenance

Every summary dict carries provenance via `_with_provenance()`: `_source` token (e.g.
`"google:gemini-3.6-flash"`, `"qwen:qwen3.8-flash"`, `"extractive_fallback"`, `"gateway:error"`),
`_generation_log`, and optionally the full `_provenance` dict. `core/provenance.py` maps
`_source` to the coloured UI chip; Supabase persists it in
`theme_summaries.generation_source` / `generation_log`.

## Quota Management (`core/llm_client.py`)

Legacy Qwen Cloud wrapper, still the shared client for the summariser/classifier legacy
paths and quota state (Sage no longer uses it — it routes through the Model Gateway).
Quota exhaustion
is tracked process-wide via flags on the `sys` module (`_aipulse_llm_quota_exceeded` …);
`LLMClient.is_quota_exceeded()` / `mark_quota_exceeded()` / `reset_quota_status()` manage
it, and `probe_quota_status()` hits `/models` to self-heal the flag instantly when quota
recovers (called before refresh runs). A process-local empty-response streak counter lets
the summariser degrade the rest of a run to the extractive engine instead of burning
retries. Set `LLM_DEBUG=1` to log prompts/responses on failures.

## Memory System (Three Layers)

- `history.json` — machine-readable run history with full articles, themed articles, and
  summaries.
- `memory.md` — human-readable wiki that appends each run as a new section.
- Supabase (PostgreSQL) — cloud persistence for cross-device access; auto-backfilled from
  `history.json` on first load; degrades gracefully (`is_available()` returns `False`
  without env vars). See [docs/SUPABASE.md](SUPABASE.md).

`get_last_run()` reads only the local `history.json` cache, which a different process may
have left stale (a background run that persisted to Supabase from another worker does not
write this machine's file). `load_latest_run_data()` therefore compares the local and
Supabase `run_timestamp` values, loads the newer cloud run when necessary, maps
`generation_source` / `generation_log` back to `_source` / `_generation_log`, and caches
the result locally. The app's `load_data()` uses this cloud-first loader so Deep Dive and
Overview never render an old run with missing provenance.

`core/history_manager.py` exposes `get_recent_context()` (injects the last 2 runs'
summaries into LLM prompts) and `purge_run()`.

### Monthly rollups (Phase 6.1 — `core/monthly_synthesis.py`)

Tier 3 of the hierarchical memory (Pillar B): one LLM macro synthesis per theme
per month in Supabase `monthly_syntheses`, rolled up from that month's Tier-2
daily briefs (`get_theme_briefs_for_month`, bounded on `trend_runs.run_date`).
`synthesize_due_monthly()` is the single runner shared by the pipeline hook and
`backfill_monthly_syntheses.py` (the future scheduled-pipeline entry point).
Due rules: missing (month, theme) rows; the current month when its row is
≥ `monthly_refresh_days` (14) old; a completed month whose row was written
mid-month (regenerates once after rollover). Input is bounded
(`monthly_synthesis_max_input_chars` / `max_runs`, evenly-spaced sampling keeps
first+last brief) and feeds only the narrative sections plus verbatim
further-reading URLs (the only citable links). Calls use `TaskType.SYNTHESISE`
with `allow_deterministic_fallback=False`; failures write no row and retry next
run. The pipeline caps calls per run (`monthly_synthesis_max_per_run`, 8 —
one month's themes);
offline/pre-migration the job skips silently. Knobs:
`get_monthly_synthesis_settings()`. The History page's Memory Timeline tab
shows the rollups read-only.

### Sage deep-research pipeline (Phase 7 — `core/sage_pipeline.py`)

Opt-in multi-agent answering (Scout → per-sub-query retrieval → Analyst →
Fact-Checker → bounded revision), every stage traced under one
`sage.pipeline` parent span and grouped in `llm_calls` by a shared
correlation id. **Full reference: [docs/SAGE.md](SAGE.md).**

### Tier-aware Sage assembly (Phase 6.2 — `core/sage_agent.py`)

`build_wiki_context()` consumes Tier 3: older **completed** months with
rollup rows render as one macro block per theme (prose condensed to
`sage_tier3_block_char_limit` + ≤3 dated milestones with verbatim links)
instead of per-date condensed Tier-2 blocks. The current month always stays
Tier-2 (rollup staleness); the recent-2-dates full-detail tier is untouched;
months without rollups keep condensed blocks; a month containing a
recent-detail date is never double-represented. Activation: real
SupabaseManager client, no source filter (rollups aggregate across sources),
≥1 eligible month — the full-coverage + recent-exclusion rules already keep
single-month windows unchanged (gating on the fetched window's month span
would break Full Archive, whose limit-truncated Tier-2 fetch can span just
one month — the 6.2 gate finding). Effective
bounds = UI filters ∩ `parse_temporal_bounds(question)` — applied to the
Tier-2 fetch too. Eligible months come from the rollup **table**, so Tier 3
extends macro reach beyond the limit-truncated Tier-2 window. Selection:
one coverage block per month first, then relevance fill
(`sage_tier3_max_blocks_per_month`), within `sage_tier3_budget_share` of the
older-tier budget (surplus flows back to condensed blocks). **Drill-down:**
the hybrid article leg receives a milestone-biased query (question + top
milestones of the most relevant rollups, temporal tokens stripped so they
can't poison bounds parsing); the FTS fallback keeps the raw question.
**10.4 drift fix:** the bias can dilute entity questions so badly that the
answer article drops out of the top-15 entirely (measured on q02/q10/q18:
raw rank 1, biased >15). When the bias is active, `_fetch_article_candidates`
now runs BOTH queries and merges via `_merge_ranked` — each article keeps
its best rank across the two lists (ties favour the biased list, so macro
drill-down is preserved; the kept entry's attached passage matches the
query that surfaced it). Cost: +1 hybrid call when the bias is active.
Kill switch `sage_tier3_enabled` restores byte-identical pre-6.2 assembly.
Knobs: `get_sage_settings()`. Stats: `tier3_block_count` / `tier3_months`
in the builder dict, surfaced in the grounding caption. Evaluation gate:
`python -m core.sage_eval --eval-gate` (legacy alias `--gate`;
macro-faithfulness two-arm eval, `eval_sets/sage_macro_faithfulness.json`,
snapshot `sage_eval_latest`).

## Hybrid Retrieval (Phase 5 — `core/retrieval.py`)

Sage's Tier-1 article evidence is retrieved by `hybrid_search()`:

- **Sparse leg:** `match_articles` Postgres FTS RPC (Phase 2.3), ranked by
  `ts_rank`. Pure matches only — no newest-first window fallback inside a
  fusion leg (`SupabaseManager.match_articles_fts`). **10.4 finding:** the
  RPC receives `websearch_to_tsquery('english', query)`, which ANDs every
  content word, so a full question matched zero articles (71/75 questions
  ran dense-only; the Phase 5 dense↔hybrid Δ0.00 was identity). **Phase
  11.1 (2026-12-14)** made query construction configurable:
  `retrieval_fts_query_mode` = `and` (default, legacy) / `or` (OR of
  content terms; `websearch_to_tsquery` understands the `or` operator, so
  no migration) / `cascade` (AND first; OR fallback when the strict query
  returns fewer than `retrieval_fts_cascade_min` rows).
  `retrieval_fts_min_coverage` filters OR rows by distinct-term overlap in
  title+summary and stable-sorts by coverage (a cheap IDF surrogate).
  Probe: AND empty for 84/88 questions; cascade fired on 88/88. The
  paired A/B (`core.eval_ab --preset fts`) found **no detectable
  end-to-end difference** (article nDCG +0.032, 95% CI -0.017..+0.081),
  so the default stays `and` until evaluation gate 9's shipping rule
  lands.
- **Dense leg (5.1):** the question is embedded through the gateway's
  EMBEDDING route (Cloudflare BGE, 768 dims) and looked up via
  `match_article_embeddings` v2, which joins article metadata and applies
  date/theme bounds **after** a 4x over-fetched ANN scan — an HNSW index with
  a WHERE filter can under-fill LIMIT (Pillar C gotcha), so the filter never
  rides the index scan.
- **Passage mode (10.3) — strictly additive:** with `passage_retrieval_enabled`
  (`get_retrieval_settings()`), ranking stays **byte-identical** to the
  article-level pipeline above; after fusion + decay, `_attach_passages()`
  calls `best_chunks_for_articles` — a scoped exact scan over ONLY the
  returned articles' chunks (`article_id` index, SQL `DISTINCT ON` keeps each
  article's best-matching chunk; milliseconds, no 26k-row global scan) — and
  attaches the passage (`passage_text` + `chunk_id` + exact `content_text`
  offsets) to each entry. The evidence brief then renders a bounded verbatim
  excerpt (`ARTICLE_PASSAGE_SNIPPET_CHARS`, 700) instead of the teaser
  snippet, and the UI popover shows it as a labelled quote; a render-time
  guard skips duplicate passage briefs (same excerpt text or same link —
  the archive stores re-ingested copies of an article as separate rows).
  Missing RPC / no embedded chunks / kill switch off → no attachment,
  output byte-identical. **Gate-caught design decision (2026-12-10):** the
  first implementation replaced the dense leg with a global chunk scan
  (`match_article_chunks`, kept for the 10.4 eval); the Phase 5 gate measured
  Recall@10 0.917 → 0.542 and p95 5.5s — passage matching surfaces primary
  sources over curated news-coverage targets, a semantic shift the standing
  recall guardrail defers to 10.4's passage-labelled eval.
- **RRF fusion (5.2):** `score = sum 1/(rrf_k + rank)` (k=60), deduped by
  article id; rank-based fusion needs no ts_rank/cosine normalisation.
- **Temporal awareness (5.3):** `parse_temporal_bounds()` extracts explicit
  boxes ("last week", "August 2026", "between June and September", "since
  July", "in 2026") and constrains both legs; caller (UI) bounds intersect
  with parsed ones. Time-decay re-ranking
  (`final = rrf * (floor + (1-floor)*exp(-age/halflife))`, gate-tuned
  floor 0.9 / halflife 180d — a tie-break, not a filter, on a ~6-month archive) applies **only to unbounded queries** — explicit historical
  questions are never freshness-biased.
- **Degradation:** each leg fails independently (no embeddings -> sparse-only;
  FTS missing -> dense-only; both empty -> Sage's Phase 2.3 FTS path ->
  newest-first window -> local client-side scoring). `hybrid_retrieval_enabled`
  (get_retrieval_settings()) is the kill switch back to FTS-only.
- **First appearances (5.4):** `theme_first_seen` (one row per theme,
  insert-if-absent at ingest in `_save_to_supabase`, backfilled from the
  archive) replaces the render-time window scan — a block is tagged FIRST
  APPEARANCE only when its run date is the theme's true archive first-seen
  date. Offline/pre-migration falls back to the legacy scan.
- **Evaluation gate:** `python -m core.retrieval_eval --gate` — dense baseline vs hybrid
  on `eval_sets/retrieval_hit_rate.json` (24 questions), Recall@k +
  p95 latency budget (3s); verdict snapshotted to `app_settings.retrieval_eval_latest`.

## Caching & Batching

- **LLM calls are batched** where possible (classification/evaluation), and summaries are
  skipped entirely when article content hashes are unchanged.
- **Two-layer cache**: `st.cache_data` (12h TTL) wraps every expensive step; `.cache/*.json`
  disk cache survives restarts; content-based SHA-256 hashing prevents redundant LLM calls.
- **Logs** go to `logs/app.log` via `core/logger.py` (`setup_logger(__name__)`).

## Self-Improving Keywords

After each classification run, the system analyses articles that fell through to classifier gates 3/4 (LLM/heuristic):

- **Auto-apply:** Terms appearing in 3+ articles for the same theme (and not already a keyword in another theme) are automatically added to the theme's keyword dict via `add_keywords_to_theme()`. Persisted to `config/custom_keywords.json`.
- **Pending review:** Lower-confidence candidates (2 articles) are stored in the Supabase `keyword_suggestions` table with status `pending` for review in the Theme Keyword Manager.

This is a purely heuristic loop — zero LLM cost — so keyword coverage improves run-over-run without external dependencies.
