# AI Pulse — Intelligence Dashboard

An AI news intelligence dashboard that aggregates, classifies, and persists AI industry developments into a longitudinal memory system. Fetches from 30+ sources, classifies into 8 strategic themes, and produces context-aware summaries that track the **evolution** of trends across runs. Includes **Sage**, an embedded AI research analyst you can chat with to explore the archive.

## 🚀 Quick Start

```bash
pip install -r requirements.txt
# Configure secrets in .streamlit/secrets.toml (see below)
streamlit run app.py
```

The first load triggers a background ingestion. Subsequent loads restore from `history.json` and only refresh if the cache is older than 12 hours.

## ✨ Key Features

- **Multi-model AI gateway** — task-typed LLM calls routed across Qwen Cloud and Gemini with fallback chains, health tracking, context-fit checks, per-request timeouts, and a hard wall-clock deadline bounding each fallback chain. [Architecture details →](docs/ARCHITECTURE.md#routing-policies)
- **Dense article embeddings** — 768-dim vectors in Supabase pgvector with per-article model provenance. This deployment runs Cloudflare Workers AI (`@cf/baai/bge-base-en-v1.5`, full index; Recall@10 was 0.917 on the curated set at migration time, and Phase 5's same-day hybrid/dense control measured 0.875 after archive growth); fresh installs default to Gemini until switched via `EMBEDDING_PROVIDER`. [Embedding providers →](docs/EMBEDDING_PROVIDERS.md)
- **Evidence depth (Phases 10.1–10.2)** — the archive now stores the actual article text (95.8% of articles carry a full body or their own summary, up from teasers) and slices it into **26,465 passage chunks** with contextual embeddings, so retrieval can target a paragraph rather than an article's average meaning. Passage-level citations land in 10.3. [Roadmap →](docs/ROADMAP_V2.md)
- **Deterministic classification** — 4-pass waterfall (keywords → TF-IDF → optional LLM → heuristic). The LLM gate can be disabled entirely once keyword coverage matures. [Modes explained →](docs/ARCHITECTURE.md#classification-modes)
- **Self-improving keywords** — after each run, missing keywords are heuristically extracted from LLM/heuristic articles and auto-applied if they appear in 3+ articles. [How it works →](docs/ARCHITECTURE.md#self-improving-keywords)
- **Non-LLM fallback** — LexRank + Luhn extractive engine produces 5-section briefs in <50ms, zero tokens, 100% faithful.
- **Full-coverage processing (Phases 4.1–4.6)** — skip visibility ("N of M articles reflected" + missed/backlog lists), fair-drain aging boost for waiting articles, budget-aware capacity, map-reduce overflow summarisation (eval-gated at 74% narrative coverage), and prioritisation refinements: recency weighting, source diversity, syndicated near-duplicate demotion, classification-gate confidence.
- **Persistent memory** — every run persisted to `history.json`, `memory.md`, and optionally Supabase. The last 2 runs' summaries are injected into the next prompt so the model reports on **evolutions**, not static snapshots.
- **Duplicate-run suppression** — a stable article-set fingerprint stops the same fetched set from being persisted twice within a configurable window.
- **Processed-article ledger** — tracks which articles have actually been included in a summary prompt, so only new/unprocessed articles are summarised and the rest are carried forward to the next run.
- **Quality evaluation** — 7 automated run metrics (3 LLM-as-judge + 4 deterministic) plus a chat-time Sage faithfulness judge, with in-app and automatic remediation. [Details →](docs/QUALITY_EVALUATION.md)
- **Sage agent** — conversational AI research analyst on its own page, grounded in the Memory Wiki archive plus **hybrid article retrieval** (pgvector dense + Postgres FTS, RRF fusion, temporal bounds and freshness-aware re-ranking) and **tier-aware assembly** (monthly macro rollups for older periods). Opt-in **🔬 deep-research mode** runs a 3-agent pipeline (Scout → Analyst → Fact-Checker, one bounded revision), every stage traced as nested spans in one Langfuse trace. Clickable citations, per-reply evidence popovers, and a chat-time faithfulness judge in both modes; bounded conversation memory, follow-up understanding, and scope-faithful persistent threads (Phase 9). [Sage reference →](docs/SAGE.md)
- **Observability** — every gateway call mirrored to the durable `llm_calls` table; OpenTelemetry traces export to Langfuse Cloud with trace-id linkage.

## 🧠 How Sage's Data Works (brief)

Sage answers questions about months of AI news without reading it all at question time. A daily pipeline **fetches → classifies (8 themes) → summarises** articles into a three-tier memory, and each question triggers **hybrid retrieval → budgeted context assembly → a cited answer** that a second LLM judges for faithfulness.

```
 Tier 3 🗺️  monthly_syntheses     macro rollups: 1 per theme per month
 Tier 2 🏙️  theme_summaries       daily briefs: 1 per theme per run
 Tier 1 🚶  articles + embeddings every article + its 768-dim meaning vector
                │
   question → word search (FTS) + meaning search (pgvector)
                → rank fusion (RRF) + date bounds
                → pack the context: recent days in full, older months
                  as rollups, top articles as evidence (~40k char budget)
                → Sage answers with clickable citations → judge scores it
```

The tier-aware assembly was eval-gated: faithfulness **0.925 → 0.975** while context cost per covered month dropped **80%** and archive reach extended from ~2 to 6–7 months.

**Phase 10.2 adds a passage layer under Tier 1.** Articles with usable full text are chunked into 26,465 sentence-boundary passages (400–800 tokens, 12% overlap, each with a title/source/date/theme prefix) and embedded individually. Retrieval still uses the article-level vectors until Phase 10.3 switches Sage to passage-level evidence and citations.

**New to AI/data engineering?** Read the diagram-heavy tour: [BLOG.md → "How Sage remembers: from news feeds to cited answers"](BLOG.md). Deeper references: [Architecture](docs/ARCHITECTURE.md) · [Supabase schema](docs/SUPABASE.md) · [Roadmap](Future.md).

## 🔮 Sage — the conversational research analyst

Sage has its own page (**Sage** 🔮 in the sidebar; Memory Wiki 🧠 keeps the archive timeline, run comparison, and monthly rollups). Two answer modes:

- **Fast (default)** — one gateway call grounded in the tier-aware context: recent days in full detail, older months as macro rollups, top articles as clickable evidence. ~10–20s.
- **🔬 Deep research (opt-in toggle)** — the Phase 7 multi-agent pipeline: a **Scout** plans 2–3 sub-queries, retrieval runs per sub-query, an **Analyst** drafts, and a **Fact-Checker** validates every statement against the context (one bounded cite-or-drop revision). Every stage is traced as nested spans in one Langfuse trace and grouped in `llm_calls` by a shared correlation id. ~30–45s.

Every reply — either mode — is graded by a chat-time faithfulness judge. **The loop closes (Phase 8):** high-scoring replies become few-shot exemplars, judge-flagged claims and your 👎 corrections become negative exemplars, an opt-in grounding guard auto-tightens Sage when rolling faithfulness dips (and auto-reverts on recovery), and a standing regression gate (`--gate8`) guards every prompt/assembly change.

**Conversations are first-class (Phase 9):** long threads stay bounded — recent turns verbatim, older turns condensed into a digest, with prior replies treated as memory rather than evidence. Short follow-ups ("what about Gemini?", "and in October?") are rewritten into standalone retrieval questions, so the archive search understands what you meant. Threads auto-save from the first turn and restore their exact research scope (window, theme, source); every reply shows the scope it was answered under, its clickable article evidence, an on-demand popover for the run briefs and monthly rollups it cited, and 👍/👎 feedback. Deep mode streams live stage progress; failed turns offer one-click retry; suggested drill-downs, starter questions, rename, search, and an enriched Markdown export round out the chat.

**The focused developer reference for all Sage & Memory Wiki work is [docs/SAGE.md](docs/SAGE.md)** (architecture, pipeline stages, improvement loop, conversation memory, knobs, evaluation gates, extension guide); start there before changing anything Sage-related. For the cross-cutting map of every evaluation approach, evaluation gate, and guardrail, see [docs/EVALUATION.md](docs/EVALUATION.md).

## 📦 Setup

### 1. Configure Secrets

Create `.streamlit/secrets.toml`:
```toml
[general]
QWEN_BASE_URL   = "https://token-plan.maas.qwencloudapi.com/compatible-mode/v1"
QWEN_MODEL      = "qwen3.8-flash"
QWEN_API_KEY    = "your-qwen-cloud-api-key"
GEMINI_API_KEY  = "your-gemini-api-key"
```

Embeddings route through the gateway's `EMBEDDING_PROVIDER` switch (code default `gemini` →
`gemini-embedding-001` via `GEMINI_API_KEY`). This deployment runs **Cloudflare Workers AI**;
to enable it, add to the same `[general]` block:

```toml
EMBEDDING_PROVIDER = "cloudflare"
CF_ACCOUNT_ID      = "your-cloudflare-account-id"
CF_API_TOKEN       = "your-workers-ai-api-token"
```

Provider options, free tiers, the migration/re-embed runbook, and the closed 14-day metrics
watch: [docs/EMBEDDING_PROVIDERS.md](docs/EMBEDDING_PROVIDERS.md).

### 2. Export Environment Variables (optional tuning)

The Model Gateway resolves provider keys through `config.settings` (st.secrets → secrets.toml → env vars → default), so `secrets.toml` alone is sufficient; OS env vars also work and additionally tune gateway behaviour:

```bash
export QWEN_BASE_URL="https://token-plan.maas.qwencloudapi.com/compatible-mode/v1"
export QWEN_API_KEY="your-qwen-cloud-api-key"
export GEMINI_API_KEY="your-gemini-api-key"
# Optional: tune per-provider request timeouts and health recovery
export QWEN_REQUEST_TIMEOUT="180"           # seconds; default 180 (large summary prompts can be slow)
export GEMINI_REQUEST_TIMEOUT="30"          # seconds; default 30
export GATEWAY_HEALTH_RESET_SECONDS="300"   # cooldown before an "unavailable" model is retried; default 300
```

### 3. Configure Supabase (Optional)

For cloud persistence, create `.env`:
```env
SUPABASE_URL=https://your-project.supabase.co
SUPABASE_KEY=your-anon-key
```

See [`SUPABASE_SETUP_GUIDE.md`](./SUPABASE_SETUP_GUIDE.md) for the full schema and migrations.

#### Supabase migration for processed-article tracking

If you are upgrading an existing Supabase project, also run:

```sql
-- In the Supabase SQL Editor, paste the contents of:
-- supabase/migrations/02_processed_articles.sql
```

This adds:

- `trend_runs.article_fingerprint` for duplicate-run detection
- `processed_articles` table for tracking which articles have been summarised

If your existing `articles` table contains duplicate `(content_hash, theme_name)` rows, clean them first before backfilling `content_hash`. See the migration file for the deduplication pattern.

#### Supabase migration for full-text acquisition (Phase 10.1)

To store extracted article bodies (`articles.content_text`) and enable the resumable
backlog, run `supabase/migrations/22_article_content.sql` in the SQL editor, then drain
the existing archive:

```bash
python backfill_content.py --limit 200   # repeat, or omit --limit to drain
```

Extraction is best-effort and polite (per-host delay, robots.txt, capped downloads).
Without the migration the pipeline's content step is a no-op and everything else
keeps working from `title + summary`.

#### Supabase migration for passage chunks (Phase 10.2)

To slice the full text into passage chunks with embeddings, run
`supabase/migrations/23_article_chunks.sql` in the SQL editor, then:

```bash
python backfill_chunks.py --limit 200   # repeat, or omit --limit to drain
```

The command chunks articles first, then embeds the new passages (both phases resume
from the database). The embedding quota is the practical limit: Cloudflare's free
tier allows roughly 5–6k passage embeddings/day, so a large archive drains over
several runs — re-running is safe. Passages store full text and exact offsets; only
the embed input is capped. Source tiering via `chunk_skip_sources` keeps
syndication-heavy outlets on article-level vectors to protect the storage budget.

### 4. Run

```bash
streamlit run app.py
```

## 🧭 Pages

| # | Page | Purpose |
|---|------|---------|
| — | Home | Dashboard with theme metrics and live ingestion status |
| 1 | Overview | Theme summary cards with provenance chips |
| 2 | Deep Dive | Per-theme articles, summaries, on-demand Gemini re-summarisation |
| 3 | Keyword Analysis | Keyword velocity analytics, word clouds |
| 4 | Sources | RSS feeds and web sources with article counts |
| 5 | Memory Wiki | 📖 Memory Timeline (run cards, coverage, 🗓️ monthly rollups), ⚖️ Compare Runs |
| 6 | Trend Analytics | Cross-run thematic momentum and theme drilldown |
| 7 | Quality Evaluation | 7 automated run metrics + chat-time Sage faithfulness, with in-app remediation |
| 8 | Feedback & Feature Requests | Feature requests, bug reports, status tracker |
| 9 | Eval Sets | Browsable registry of git-tracked eval question sets (`eval_sets/*.json`) with latest run scores + gate verdicts |
| 10 | Dev Blog | Searchable, label-filterable rendering of the `BLOG.md` engineering journal |
| 11 | **Sage** 🔮 | The conversational research analyst: persistent conversations, research scope, **🔬 deep-research toggle** (Scout → Analyst → Fact-Checker), pipeline-detail expander |
| 12 | **Product Roadmap** 🗺️ | Aggregated product-language roadmap across both programs (Phases 0–9 shipped, 10–15 in progress): what we've built, what's next, and how each phase was verified |

## 🎯 The 8 Strategic Themes

1. **Agentic Systems & DevTools** — agentic workflows, RAG, MCP, LangChain/LangGraph
2. **Frontier Models & Benchmarks** — model releases, MoE, KV cache, GPQA/SWE-bench
3. **Hardware, Compute & LLMOps** — NVIDIA, TPU, GPU, Kubernetes, edge inference
4. **Enterprise Strategy & ROI** — funding, acquisitions, IPO, enterprise revenue
5. **Governance, Safety & Policy** — EU AI Act, export controls, sovereign AI, NIST
6. **AI Security & Trust** — prompt injection, jailbreaks, guardrails, agent hijack
7. **AI-Assisted Software Engineering** — Cursor, Claude Code, Copilot, AI code review
8. **Robotics & Embodied AI** — humanoids, VLA/world models, robotaxi, sim-to-real, manipulation *(added 2026-11-28; ~105 archived articles reclassified into it)*

## 🧪 Tests

```bash
python -m pytest tests/                    # full suite: 1,042 tests (final check only)
python -m pytest tests/test_summariser.py  # targeted: prefer during iteration (<0.5s)
python -m pytest -m integration tests/     # opt-in: real LLM + Supabase wiring
```

During iteration, run only the 1–2 test files touching the changed code — see the
[AGENTS.md](AGENTS.md) cheat sheet. Root-level `test_*.py` scripts are manual smoke tests,
not pytest tests.

## 📁 Docs

| Document | What's Inside |
|---|---|
| [CLAUDE.md](CLAUDE.md) | Always-loaded agent rules: testing directive, configuration gotchas, documentation routing table |
| [Architecture](docs/ARCHITECTURE.md) | Classification modes, 4-pass waterfall, system diagrams, gateway internals, routing policies, summarizer pipeline, quota, memory, caching |
| [Quality Evaluation](docs/QUALITY_EVALUATION.md) | Judge metrics table (7 run metrics + chat-time Sage faithfulness), page-7 execution model (checkpointing, judge model selector), in-app + auto remediation |
| [Evaluation, Guardrails & Gates](docs/EVALUATION.md) | **The single reference for measurement**: classifier-gate vs evaluation-gate vocabulary, every evaluation approach, gate inventory with pass rules and snapshots, runtime guardrails and kill switches, and the planned Phase 11–15 instruments |
| [Sage](docs/SAGE.md) | **The focused Sage & Memory Wiki reference**: page map, fast path, deep-research pipeline stages + degradation, tracing, conversations, knobs, eval gates, extension guide |
| [Pages](docs/PAGES.md) | Per-page reference for all 12 pages and app.py |
| [Configuration](docs/CONFIGURATION.md) | Secrets/env resolution, settings constants, custom_settings/custom_keywords, gateway tunables, content-extraction and passage-chunk knobs |
| [Supabase](docs/SUPABASE.md) | Schema, migrations (incl. full text + passage chunks), RLS, app_settings KV store, test isolation |
| [Embedding Providers](docs/EMBEDDING_PROVIDERS.md) | Live Cloudflare Workers AI pipeline, provider options (Gemini code default, Jina, self-deployed Render), adapter/re-embed runbook, passage-chunk embeddings + quota, closed metrics-watch results |
| [Roadmap v2](docs/ROADMAP_V2.md) | **The next program (Phases 10–15)**: evidence depth → measurement validity → story clustering → structured answers → delivery → hardening, with deliverables, gates, and sequencing. The aggregated product-language view of both programs is the in-app **🗺️ Product Roadmap** page |
| [Future.md](Future.md) | Standing Sage RAG roadmap: hybrid retrieval, temporal awareness, hierarchical memory, multi-agent synthesis, improvement loop |
| [Roadmap History](docs/ROADMAP_HISTORY.md) | Implementation notes for every completed phase (0–9, 10.1–10.2) |
| [BLOG.md](BLOG.md) | Engineering lessons learned, dated entries grouped by 2-week blocks |

## 📈 Performance & Monitoring

- **Logs** — `logs/app.log` (console + file handler)
- **Cache** — `st.cache_data` with 12h TTL + `.cache/*.json` disk persistence
- **Content hashing** — SHA-256 skips redundant LLM calls when articles are unchanged
- **Cloud sync** — Supabase sync status shown in sidebar; first load backfills `history.json` → Supabase

---

*Built for AI Engineering & Product Managers to track the high-signal frontier of the industry.*
