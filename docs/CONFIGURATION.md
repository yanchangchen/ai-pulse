# Configuration Reference

Where every setting lives, how it is resolved, and the gotchas. Read this before touching
`config/`, secrets, environment variables, or anything that reads summariser parameters.

## `.streamlit/secrets.toml`

Read by `config/settings.py` `_get_secret()` in order: `st.secrets` → direct TOML parse →
env vars → default. Keys: `QWEN_BASE_URL` (default Token Plan endpoint
`https://token-plan.maas.qwencloudapi.com/compatible-mode/v1`), `QWEN_MODEL` (default
`qwen3.8-flash`), `QWEN_API_KEY` (falls back to `DASHSCOPE_API_KEY`), `GEMINI_API_KEY`, `GEMINI_MODEL` (default
`gemini-3.8-flash`; `GEMINI_AVAILABLE_MODELS` lists the switchable set — stable/GA
models only), `GEMINI_EMBEDDING_MODEL` (default `gemini-embedding-001`),
`EMBEDDING_PROVIDER` (default `gemini`; set to `cloudflare` only in a migration window),
`CF_ACCOUNT_ID` / `CF_API_TOKEN` (Cloudflare Workers AI embeddings),
`CLOUDFLARE_EMBEDDING_MODEL` (default `@cf/baai/bge-base-en-v1.5`),
and Langfuse tracing: `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`,
`LANGFUSE_HOST` (default `https://cloud.langfuse.com`; US region
`https://us.cloud.langfuse.com`).

## `.env`

Optional Supabase persistence: `SUPABASE_URL`, `SUPABASE_KEY`. See [docs/SUPABASE.md](SUPABASE.md).

## Embedding pipeline (Phase 3)

Settings are read through `get_embedding_settings()` (`config/settings.py`), which merges
`config/custom_settings.json` over these defaults. Never hardcode them.

| Setting | Default | Meaning |
|---|---|---|
| `embedding_enabled` | `true` | Gates the ingest-time embed step |
| `embedding_batch_size` | `50` | Texts per embedding call |
| `embedding_model` | selected route's gateway key | **Gateway provider key** (not a raw model id), tracking `EMBEDDING_PROVIDER` — `gemini-embedding-001` by default, `cloudflare-bge-base-en-v1.5` after the switch. `core/embedding.py::_preferred_embedding_model()` ignores values not registered in `get_gateway().providers` and silently falls back to the routing default. A stale `custom_settings.json` override can pin the old provider — update or remove it during the migration window |
| `embedding_dimensions` | `768` | Must match `article_embeddings.embedding vector(768)`; `EMBEDDING_DIMENSIONS` env/secret overrides the default |
| `embedding_backfill_sleep` | `0.5` | Seconds between backfill batches (rate-limit headroom) |

Provider credentials: `GEMINI_API_KEY` (default route) and `CF_ACCOUNT_ID` +
`CF_API_TOKEN` (Cloudflare Workers AI embeddings). Both routes are 768-dim; each policy has
**no fallback**, because vectors from different models are not comparable.

**Implemented (Phase 3.5).** `CloudflareProvider`
(`core/ai_gateway/providers/cloudflare.py`) implements `embed()` against the
OpenAI-compatible endpoint; the adapter validates one vector per input, non-empty vectors
and the requested width, and `_execute_inner()` bypasses whole-batch context-fit for
embedding tasks (Cloudflare's 512-token cap is per text). `insert_article_embeddings()` is an
idempotent upsert on `article_id`, so the migration window can overwrite existing rows.

| Provider | New keys |
|---|---|
| Cloudflare Workers AI | `CF_ACCOUNT_ID`, `CF_API_TOKEN`, `EMBEDDING_PROVIDER=cloudflare` (optional `CLOUDFLARE_EMBEDDING_MODEL`) |
| Jina AI (future) | `JINA_API_KEY` |
| Render service (future) | `EMBEDDING_SERVICE_URL`, `EMBEDDING_SERVICE_TOKEN` |

> **Safe switch:** `EMBEDDING_PROVIDER` (default `gemini`) is the deliberate switch —
> credentials alone do not move the live route. Flip it as the first step of a controlled
> migration window, then re-embed every existing row and drain the backlog before enabling
> retrieval. Do not leave it half-switched: old Gemini and new BGE vectors in one index make
> distances meaningless. **This deployment completed the switch on 2026-11-10**
> (`EMBEDDING_PROVIDER=cloudflare`; 6,304/6,304 rows uniform, backlog 0, Recall@10 = 0.833).

See [docs/EMBEDDING_PROVIDERS.md](EMBEDDING_PROVIDERS.md) for models, free tiers, the adapter
contract, and the re-embed runbook. `embedding_dimensions` stays `768` for all three options;
only a non-768 model would require a migration.

## Content extraction & passage chunking (Phases 10.1–10.2)

Both paths read through their merge helpers — `get_content_settings()` and
`get_chunk_settings()` (`config/settings.py`) — with `custom_settings.json`
overriding env/secrets defaults. Never hardcode them. Extraction and chunking are
best-effort ingest steps and can never fail a run.

**Full-text acquisition (10.1)** — `core/content_extractor.py`,
`backfill_content.py`:

| Setting | Default | Meaning |
|---|---|---|
| `content_extraction_enabled` | `true` | Kill switch for the ingest-time extraction pass |
| `content_fetch_timeout` | `15` | Per-request timeout (seconds) |
| `content_min_chars` | `400` | Minimum extracted body to count as `full`; below it the row is `summary_only` |
| `content_max_chars` | `200000` | Stored-body cap |
| `content_max_html_bytes` | `2000000` | Download cap before parsing |
| `content_per_host_delay` | `1.0` | Politeness spacing per host (seconds) |
| `content_respect_robots` | `true` | Cached robots.txt checks; violations become `skipped` |
| `content_backfill_limit` | `50` | Articles attempted per pipeline run by the bounded ingest pass |
| `content_max_attempts` | `3` | Retry cap for `failed` rows before they become terminal |
| `content_user_agent` | descriptive AIPulse UA | Sent with every fetch |

**Passage chunks (10.2)** — `core/chunker.py`, `backfill_chunks.py`:

| Setting | Default | Meaning |
|---|---|---|
| `chunking_enabled` | `true` | Master kill switch (chunking + chunk embedding) |
| `chunk_embedding_enabled` | `true` | Pauses only the chunk-embed pass |
| `chunk_min_tokens` / `chunk_max_tokens` | `400` / `800` | Target passage size (tokens, ~3 chars each); hard cap enforced |
| `chunk_overlap_ratio` | `0.12` | Whole-sentence tail carried into the next passage |
| `chunk_max_per_article` | `20` | Passages per article; beyond this the article is marked `truncated` |
| `chunk_chars_per_token` | `3.0` | Repo-standard heuristic used for token estimates and the cap |
| `chunk_context_prefix_max_chars` | `300` | Cap on the `title · source · date · theme · heading` prefix |
| `chunk_embed_max_chars` | `1500` | Derive-at-embed-time cap (prefix + head) — the Cloudflare route accepts ≤512 tokens per text |
| `chunk_backfill_limit` | `25` | Articles chunked per pipeline run by the bounded ingest pass |
| `chunk_skip_sources` | The Verge AI, Wired AI, TechCrunch AI, MIT Technology Review AI, The New Stack | Storage-gate tiering: these keep article-level teaser vectors, no passage depth |

The `CHUNK_*` / `CONTENT_*` env vars (or `secrets.toml` values) override the
constants; `chunk_skip_sources` accepts a list in `custom_settings.json` or a
comma-separated env string. Backfill CLIs: `python backfill_content.py` and
`python backfill_chunks.py` (`--embed-only`, `--reembed`,
`--include-all-sources`). Both use the database as the cursor, so an interrupted
drain resumes on the next run.

## Gateway provider init

`ModelGateway._init_providers()` (`core/ai_gateway/gateway.py`) resolves
`GEMINI_API_KEY` / `QWEN_API_KEY` / `QWEN_BASE_URL` **through the `config.settings`
constants**, i.e. the same `st.secrets` → secrets.toml → env vars → default chain. Keys
stored only in `secrets.toml` are visible to the gateway; plain OS environment variables
also work.

> Historical gotcha (now fixed — see BLOG.md 2026-09-11): an earlier version read
> `os.getenv(...)` directly inside `_init_providers`, which started the gateway with zero
> providers when keys lived only in `secrets.toml` — every gateway task then silently
> landed on the deterministic fallback ("Non-LLM" / "gateway:error" provenance chips).

Gateway behaviour tunables (OS env vars): `QWEN_REQUEST_TIMEOUT` (default 180s — large
summary prompts can exceed 60s under load), `GEMINI_REQUEST_TIMEOUT` (default 30s,
enforced as a hard wall-clock deadline — see ARCHITECTURE.md; the SDK retry loop is
additionally capped at 2 attempts / 2s max delay), `GATEWAY_HEALTH_RESET_SECONDS`
(default 300s).

## Langfuse tracing (Phase 0.3, Pillar F)

`core/ai_gateway/tracing.py` emits one OpenTelemetry span per gateway
execution and exports it OTLP to Langfuse. **Env-gated**: with either key
absent (or the `opentelemetry-*` packages uninstalled) tracing is a silent
no-op — no network, no threads, `trace_id` stays `None` in `llm_calls`.
Keys resolve through the same `config.settings` chain, so
`.streamlit/secrets.toml` or plain env vars both work. Dependencies:
`opentelemetry-sdk`, `opentelemetry-exporter-otlp-proto-http`
(requirements.txt). Switching to another OTLP backend (e.g. self-hosted
Phoenix) means changing `LANGFUSE_HOST` / the exporter in `_configure()`,
nothing else.

## Core constants — `config/settings.py`

Source of truth for `DAYS_LOOKBACK` (14), `CACHE_TTL_SECONDS` (12h), `FETCH_WORKERS` (8),
evaluation budgets, and the **model-aware context-window table**
(`QWEN_MODEL_CONTEXT_WINDOWS` / `get_qwen_context_window()` — qwen3.8-flash and
qwen3.8-max both expose a native 1M-token window).

## Summariser tuner settings — `config/custom_settings.json`

The Quality Evaluation page's summariser tuner persists temperature / max_tokens /
strict-faithfulness overrides to `config/custom_settings.json` via
`load_custom_settings()` / `get_summariser_settings()` — code that reads summariser params
must go through that merge, not hardcode defaults.

Phase 4.3–4.6 ranking/capacity knobs share the same merge: `aging_boost_per_run`
(2.0), `max_articles_per_summary` (50), `article_summary_chars` (300),
`mapreduce_batch_size` (12), `mapreduce_max_batches` (8), `recency_weight` (1.0),
`source_diversity_penalty` (1.5), `near_duplicate_penalty` (4.0),
`near_duplicate_threshold` (0.8), `gate_confidence_weight` (0.5). Each Phase 4.6
signal disables at 0; all 0 plus `aging_boost_per_run` 0 restores legacy
relevance ranking.

The overlay is **Supabase-backed** (`app_settings` table, key `custom_settings`): loads are
remote-first (remote row wins and refreshes the local file as an offline cache; the remote
fetch is TTL-cached ~30s), saves write through to both. Same for the auto-remediation state
(`data/auto_remediation_state.json`, key `auto_remediation_state`) — this is what makes
evaluation-driven config survive app restarts and Streamlit Cloud redeploys, where the
local filesystem is wiped on every git push. Accessors:
`core/supabase_client.py` `get_app_setting()` / `upsert_app_setting()` — see
[docs/SUPABASE.md](SUPABASE.md).

## Hybrid retrieval settings (Phase 5)

`get_retrieval_settings()` merges `_RETRIEVAL_DEFAULTS` with the same
`custom_settings.json` / `app_settings` overlay: `hybrid_retrieval_enabled`
(True; False restores the FTS-only Sage path), `rrf_k` (60),
`retrieval_dense_candidates` / `retrieval_sparse_candidates` (50 each),
`retrieval_time_decay_floor` (0.9) and `retrieval_time_decay_halflife_days`
(180) — gate-tuned so decay is a tie-break, not a filter — the decay applies only to queries without explicit temporal bounds.
**Phase 10.3:** `passage_retrieval_enabled` (True) attaches each returned
article's best-matching passage after fusion (`best_chunks_for_articles`,
strictly additive — ranking unchanged); False / missing RPC / no embedded
chunks → byte-identical article-level output with teaser evidence only.
**Phase 11.1:** `retrieval_fts_query_mode` (`and` default; `or`;
`cascade` = AND first, OR fallback below `retrieval_fts_cascade_min` = 5)
and `retrieval_fts_min_coverage` (0 = off; filters and coverage-sorts OR
rows). The paired A/B found the cascade leg fires on 88/88 questions but
no detectable end-to-end improvement, so the default stays `and`; see
[EVALUATION.md](EVALUATION.md) §3.8 and `python -m core.eval_ab --preset fts`.

## `config/custom_keywords.json`

Persisted custom theme keywords (added via the Theme Keyword Manager, the classifier's
self-improvement loop, or approved watchlist suggestions) — hot-reloaded by the classifier. See
[docs/ARCHITECTURE.md](ARCHITECTURE.md#self-improving-keywords).
