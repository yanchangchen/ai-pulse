# Sage Reference (Developer)

**The focused home for everything Sage and Memory Wiki.** Future changes to
the conversational analyst, its data assembly, the deep-research pipeline,
or the Memory Wiki pages should start here. Routing: this doc covers
`core/sage_agent.py`, `core/sage_pipeline.py`, `core/sage_conversations.py`,
`pages/11_Sage.py`, and the Sage-facing parts of `pages/5_History.py`.

Related depth: [ARCHITECTURE.md](ARCHITECTURE.md) (pipeline, retrieval,
tier-aware assembly), [SUPABASE.md](SUPABASE.md) (schema),
[QUALITY_EVALUATION.md](QUALITY_EVALUATION.md) (judges),
[EMBEDDING_PROVIDERS.md](EMBEDDING_PROVIDERS.md) (vectors).
Newcomer-friendly trilogy in `BLOG.md` (filter by the `explainer` label,
read in this order): 1) "How Sage remembers: from news feeds to cited
answers" (data), 2) "Agentic Sage: how the deep-research pipeline thinks"
(agents), 3) "Sage end to end: data, agents, and the grades that keep them
honest" (capstone).

---

## 1. What Sage is

Sage is the conversational AI research analyst embedded in AI Pulse. It
answers questions about the archived AI-news intelligence (months of daily
runs across 8 strategic themes) with a strict voice: **Direct Answer →
Evidence (chronological, cited) → "My read on this:"**. It never answers
from parametric memory — every reply is grounded in a context assembled
from the archive, and every claim is citable.

### Page map (Phase 7 reorganisation, 2026-11-28)

| Page | Role |
|---|---|
| `pages/11_Sage.py` — **Sage** 🔮 | The chat: conversations bar (load/new/save/export/delete), Research Scope expander (period presets, theme, source), **🔬 Deep research toggle**, Active Scope badge, chat with provenance/grounding/pipeline captions and evidence popovers |
| `pages/5_History.py` — **Memory Wiki** 🧠 | The archive browser: Memory Timeline (run cards, coverage captions, backlog/aged-out expanders, 🗓️ Monthly Syntheses Tier-3 expander) + Compare Runs |

Both live in the sidebar's "Sage & memory" group (`core/shared_sidebar.py`
`_NAV_GROUPS`, keys `sage` / `memory`). Sage requires Supabase (it grounds
in the cloud archive); Memory Wiki degrades to the local cached run.

Session state is namespaced `sage_*` (`sage_messages`, `sage_current_conv_id`,
`sage_conv_title`, `sage_period_preset`, `sage_selected_theme`,
`sage_deep_mode`) — all owned by the Sage page.

---

## 2. The data Sage stands on (summary)

Three memory tiers (details: ARCHITECTURE.md "Monthly rollups" + "Tier-aware
Sage assembly", SUPABASE.md):

```
 Tier 3  monthly_syntheses     1 macro rollup per theme per completed month
 Tier 2  theme_summaries       1 daily brief per theme per run
 Tier 1  articles + embeddings every article + its 768-dim meaning vector
```

**Evidence-depth status (Phases 10.2–10.3, both closed).** A passage layer
sits under Tier 1: `article_chunks` stores 26,465 sentence-boundary passages
with `halfvec(768)` embeddings and exact offsets into `articles.content_text`.
Since 10.3 (closed 2026-12-11), Sage's Tier-1 evidence briefs carry the
retrieved article's best-matching passage (verbatim excerpt + offsets) —
**ranking itself stays article-level** (the passage layer is strictly
additive; see below). Sparse-only hits, tiered sources, and unembedded
chunks keep teaser evidence. 10.3 gates: retrieval Recall@10 0.917 = control
(p95 1989.5ms), gate8 1.000 (8/8), budget +1.11% mean / +6.60% max, zero
duplicate passages, citation support **96.0% on 50 human-checked claims**
(per-fact standard; see §8).

Read-only consumer outside the chat: `core/trend_synthesis.py` (Trend
Analytics page's 🔮 Landscape Briefing) reuses `build_wiki_context` +
`SAGE_CHAT` routing with its own citation-free prose persona — it does not
modify Sage's prompts or assembly (docs/PAGES.md §6).

`build_wiki_context()` (core/sage_agent.py) packs a ~40k-char budget:
Tier-1 article evidence (~30%, hybrid retrieval, milestone-biased query when
Tier 3 is active) + recent-2-dates full Tier-2 blocks + Tier-3 rollup blocks
for older completed months + condensed Tier-2 for the rest. Returns
`{context, run_count, date_count, date_range, article_count, articles,
tier3_block_count, tier3_months}`.

**Phase 10.3 — passage evidence (strictly additive):** in passage mode
(`passage_retrieval_enabled`, `get_retrieval_settings()`) hybrid ranking is
byte-identical to Phase 5; after fusion, `best_chunks_for_articles` (scoped
exact scan over the returned articles' chunks) attaches each article's
best-matching passage. A brief with a passage renders a bounded **verbatim
excerpt** (`ARTICLE_PASSAGE_SNIPPET_CHARS`, 700 chars) labelled "Passage
(verbatim excerpt)" instead of the teaser snippet; the persona grounds
specific claims in the passage text and may quote it directly. The rendered
`articles` payload carries `passage_text` (the excerpt) + `chunk_id` /
`start_char` / `end_char` / `chunk_index`, and the UI popover shows it as a
📄 labelled quote. A render-time guard skips duplicate passage briefs (same
excerpt text or link — re-ingested article copies share a link across runs).
No passage (sparse-only hits without chunks, tiered sources, unembedded
chunks, kill switch off, missing RPC) → the legacy teaser brief,
byte-identical. Details: ARCHITECTURE.md "Hybrid Retrieval", SUPABASE.md
`best_chunks_for_articles`.

**Phase 11.1 — FTS query modes:** the sparse leg's query construction is a
setting, not hardcoded. `retrieval_fts_query_mode` = `and` (default,
legacy `websearch_to_tsquery`), `or` (OR-of-question-terms), or `cascade`
(AND first; OR fallback when the strict query returns fewer than
`retrieval_fts_cascade_min` rows). `retrieval_fts_min_coverage` filters
OR rows to those sharing N distinct question terms and stable-sorts by
coverage. On the 10.4 set the cascade arm fired the sparse leg on
**88/88** questions (from 4/88) but the paired A/B found **no detectable
end-to-end difference** (article nDCG +0.032, 95% CI -0.017..+0.081), so
the default stays `and`. Re-gate with
`python -m core.eval_ab --preset fts --metric article_ndcg`. See
[EVALUATION.md](EVALUATION.md) §3.8.

---

## 3. Fast path (default)

```
question → condense_question() → build_wiki_context() → chat_with_sage() → one SAGE_CHAT call
```

**Phase 9.2 — follow-up condensation:** before assembly the UI runs
`condense_question(messages)`. When a completed prior exchange exists and
the latest message is short (< `sage_condense_trigger_chars`) with
fragment/anaphora markers ("what about Gemini?", "and in October?"), one
cheap `SAGE_CONDENSE` call (temp 0.1, 150 tokens) rewrites it into a
standalone question. **Only retrieval sees the rewrite** (wiki assembly +
deep-mode Scout via the `question=` override); the conversation fold and
the faithfulness judge keep the original message. Any failure, overlong
output, or `sage_condense_enabled=False` → the raw question (never fatal).
The UI captions the rewrite ("🔎 Interpreted as: …").

`chat_with_sage(messages, wiki_context)` folds `SAGE_SYSTEM_PROMPT` +
context + conversation into one prompt (providers take a single prompt — no
separate system channel), routes `TaskType.SAGE_CHAT` (Qwen primary, Gemini
fallbacks, **no deterministic fallback** — a rule-based stand-in for Sage's
persona would fabricate analysis), and returns
`{"response": str, "provenance": dict|None}`. Total failure surfaces as a
friendly notice string (dedicated 429 notice when every model quota-failed).

**Phase 9.1 — bounded conversation memory:** the conversation is folded by
`fold_conversation()` (shared with the deep pipeline). Under
`sage_history_char_budget` (16k chars) it is the legacy verbatim fold,
byte-identical. Over budget, the last `sage_history_verbatim_msgs` (6)
messages stay verbatim and older turns render as an extractive
"EARLIER CONVERSATION (condensed memory — NOT evidence)" digest bounded by
the budget remainder (oldest entries dropped first; deterministic, no extra
LLM call). Notice messages (`kind: "notice"`) never enter the prompt. The
persona declares prior replies conversation memory, never evidence — every
claim must be re-grounded in the current context (this also stops recycled
stale citations from tripping the faithfulness judge). Kill switch:
`sage_history_budget_enabled`.

The UI then: renders the reply, captions engine provenance + grounding
stats, shows the evidence popover (`articles` payload, also persisted on the
message), and fires the chat-time faithfulness judge
(`record_sage_faithfulness`, daemon thread, judges the reply against the
exact context; rows → `sage_evaluations`, charted on page 7).

---

## 4. Deep-research pipeline (Phase 7 — the agentic approach)

Opt-in via the **🔬 Deep research toggle** on the Sage page (default OFF;
per-session). Kill switch: `sage_deep_research_enabled` in
`get_sage_settings()` — when off, deep requests delegate to the fast path.

Three agents, one question, **one Langfuse trace**:

```
        ┌────────────────────────────────────────────────────────┐
        │  span: sage.pipeline  (one trace, one correlation_id)  │
        │                                                        │
        │  1. SCOUT (sage_scout)                                 │
        │     question + scope → 2-3 focused sub-queries (JSON)  │
        │            │                                           │
        │  2. RETRIEVAL per sub-query (span: sage.retrieval)     │
        │     hybrid_search each → AUGMENT the fast-path         │
        │     evidence (base articles first, scout finds append, │
        │     dedupe by link; wiki narrative kept as-is)         │
        │            │                                           │
        │  3. ANALYST draft (sage_analyst)                       │
        │     persona + rebuilt context + conversation → draft   │
        │            │                                           │
        │  4. FACT-CHECKER (sage_factcheck)                      │
        │     every draft statement vs context → JSON            │
        │     {unsupported_claims: [{claim, reason}]}            │
        │            │                                           │
        │  5. ANALYST revision (bounded: 1)                      │
        │     only if claims flagged: DROP unless explicitly     │
        │     supported — never rephrase into new claims         │
        └────────────────────────────────────────────────────────┘
```

Implementation: `core/sage_pipeline.py::chat_with_sage_deep(messages,
wiki_context, supabase=..., theme_filter=..., date_from=..., date_to=...,
source_filter=..., question=..., progress=...)`. The optional `question`
override (Phase 9.2) feeds the Scout the condensed standalone follow-up;
the Analyst's conversation fold keeps the original messages and uses the
same bounded `fold_conversation()` as the fast path (Phase 9.1).
`progress` (Phase 9.5) is a `callable(label)` invoked at each stage
boundary — the UI renders it in `st.status`; callback errors are swallowed.

| Stage | Task type | Temp / max tokens | On failure |
|---|---|---|---|
| Scout | `SAGE_SCOUT` | 0.3 / 400 | sub-queries = [question] (pipeline continues) |
| Retrieval | — (hybrid_search per sub-query) | — | keep the fast-path evidence |
| Analyst draft | `SAGE_ANALYST` | 0.4 / 3000 | notice string (same semantics as fast path) |
| Fact-Checker | `SAGE_FACTCHECK` | 0.1 / 900 | publish draft; `factcheck_ok=False` recorded (an outage never blocks answers and never masquerades as a clean check) |
| Revision | `SAGE_ANALYST` | 0.3 / 3000 | keep draft; `revised=False` |

Design rules:

- **Return contract superset**: `{"response", "provenance", "articles",
  "context", "pipeline": {mode, sub_queries, unsupported_claims,
  factcheck_ok, revised, stages[], correlation_id, trace_id}}`. The UI reads
  `response`/`provenance` exactly as the fast path; `articles` is the merged
  evidence list; **`context` is the rebuilt context** — the faithfulness
  judge must see what the answer actually saw.
- **Bounded loop**: at most `sage_deep_max_revisions` (1) revision. The
  Fact-Checker is a gate, not a debate. Revision rule: flagged statements are
  **dropped entirely** unless explicitly supported — never rephrased into
  new assertions (gate run 1 lesson: embellished narratives survived a
  softer cite-or-drop revision).
- **Evidence is augmented, never replaced**: the fast path's milestone-biased
  articles are eval-validated grounding and stay first; scout finds append
  within the budget. (Gate run 1 replaced them and faithfulness regressed
  0.950 → 0.863; the Fact-Checker also treats exaggeration/generalization
  beyond the source text as unsupported.)
- **Defensive parsing**: Scout/Fact-Checker JSON is extracted tolerantly
  (fenced → bare → brace slice); parse failure degrades, never raises.
- **Verbatim links only**: evidence links come from stored articles; the
  persona forbids inventing URLs.
- **Single-threaded orchestration**: gateway calls run via `asyncio.run`
  inside the ambient `pipeline_span` context, so OTel contextvars nest every
  child span correctly. Do NOT move stages into ThreadPoolExecutor workers
  without copying context (spans would orphan).

### Observability (Pillar F, made real)

- `tracing.pipeline_span(name, attributes)` (core/ai_gateway/tracing.py) is
  the public parent-span helper; nesting is automatic via
  `start_as_current_span`. No-op when tracing is off.
- One reply = one trace: `sage.pipeline` → `gateway.sage_scout`,
  `sage.retrieval` ×N (each containing its `gateway.embedding` child),
  `gateway.sage_analyst`, `gateway.sage_factcheck`, optional second
  `gateway.sage_analyst`. Parent attributes: `sage.sub_queries`,
  `sage.unsupported_claims`, `sage.revised`, `sage.factcheck_ok`.
- Every agent request shares one `correlation_id` → the `llm_calls` rows
  for a reply group by it; `trace_id` links them to the Langfuse trace.
- The UI's "🔬 Pipeline detail" expander shows sub-queries, the stage table
  (ok/latency/model), flagged claims, and both ids.

---

## 5. The improvement loop (Phase 8)

Phases 0–7 *measured* Sage; Phase 8 feeds the signal back into the agent.
Four mechanisms, all auditable:

### 5.1 Exemplar memory (`core/sage_exemplars.py`)

`build_exemplar_block()` builds a bounded few-shot preamble from the
improvement corpus and injects it between persona and context in **both**
answer modes:

- **Positive** — newest replies scored ≥0.95 by the judge: question +
  condensed answer (the *shape* of a well-grounded answer, not its facts).
  Hard cap: 2 positives.
- **Negative** — judge-flagged unsupported claims from recent replies
  (≤2 rows × ≤2 claims), plus human corrections (5.3, ≤2): concrete failure
  patterns to avoid.

Budget `sage_exemplar_max_chars` (2500); kill switch `sage_exemplars_enabled`.
Empty corpus → empty block → prompt unchanged. No per-reply context copy is
stored (the live context is already in the prompt; exemplars teach shape).

### 5.2 Grounding guard (`core/sage_guard.py`)

The agent-side counterpart of the summariser's auto-remediation, **with the
reversibility the summariser tuner lacks**:

- Checked fire-and-forget after every successful judge insert.
- **Trigger**: rolling mean (last 20 judgments, shared definition
  `rolling_sage_faithfulness`) < 0.8 with ≥10 judgments → sets
  `sage_strict_grounding`: both paths append a STRICT GROUNDING MANDATE
  (cite-or-drop, no extrapolation/framing) and cap temperature at 0.2 on
  the answer/draft calls (Scout and revision keep their own 0.3).
- **Revert**: rolling mean ≥ 0.85 (hysteresis — judge noise can't oscillate
  the mode) → flag cleared automatically.
- **Audit**: every action appended to `app_settings.sage_grounding_state`
  (+ local mirror), history capped at 20; status card on page 7.
- Disabled by default; armed via the 🛡️ toggle on Quality Evaluation.

### 5.3 Human feedback (`sage_reply_feedback` table)

👍/👎 on every Sage reply; 👎 opens an optional correction box. Ratings
persist (Supabase + local JSON fallback) and ride on the message dict.
Down-ratings **with corrections** become "READER CORRECTION" negative
exemplars — the loop learns from people as well as the judge. Recent
ratings surface on the Feedback page.

### 5.4 Shipping rule (`python -m core.sage_eval --eval-gate9`)

**The shipping rule (Phase 11.4, 2026-12-17): any change to Sage context
assembly, prompts, or answer-affecting settings ships only if evaluation
gate 9 does not block it.** Run:

```
python -m core.sage_eval --eval-gate9 \
    --arm-a <control> --arm-b <candidate> \
    [--overrides-a JSON] [--overrides-b JSON] [--seeds 3]
```

Gate 9 wraps the Phase 11.1 paired A/B harness (`core.eval_ab`, preset
`sage`): both arms answer the same questions, 3 seeds each, paired per
question, and the mean delta (B − A) gets a bootstrap 95% CI. The
decision is mechanical:

| Paired CI | Decision |
|---|---|
| entirely below zero (significant regression) | **BLOCK** — do not ship |
| entirely above zero (significant improvement) | **SHIP** — the rule allows it |
| includes zero (`no_detectable_difference`) | **DO NOT SHIP ON A NULL RESULT** — it is not evidence of improvement; keep the current default |
| fewer than 2 paired questions | **insufficient_data** — no decision |

Verdict snapshots to `sage_eval_gate9_latest`; the CI band and
per-question deltas render in the **🚦 Shipping Gates** section of the
Quality Evaluation page (page 7), next to the judge-calibration and
answerability status. The legacy alias `--gate9` works too.

**Gate 8 is retained for historical comparison only.** It
(`--eval-gate8`, `--gate8`) still runs the absolute macro-set check against
the live rolling baseline and the previous gate8 snapshot, and still
snapshots to `sage_eval_latest` (arm `gate8`) — but it is no longer the
shipping gate for answer/assembly changes. Gate 9 keeps its own key so
the gate 8 baseline is never overwritten.

**Phase 11.1 (2026-12-14):** the paired harness was validated by its
self-check (A/A false positives 3.5%, injected 5% degradation detected
20/20). A null paired result is not evidence of improvement — the null
decision above is deliberate.

**Signal-quality fix (Phase 8):** the live judge's context truncation
(`EVAL_SAGE_CONTEXT_CHARS`) was raised 8000 → 60000. Contexts are ~35k chars
chronological-ascending with evidence last; the 8k prefix showed the judge
only the oldest narrative and systematically scored recent citations as
unsupported (live baseline ~0.31 vs controlled-gate 0.9+). The guard and
the gates are only meaningful with a trustworthy judge.

---

## 6. Conversations

`core/sage_conversations.py`: Supabase-primary (`sage_conversations` table,
`sync_metadata` fallback pre-migration), local JSON mirror
(`data/sage_conversations.json`). API: `list_saved_conversations`,
`get_conversation`, `save_conversation(messages, conv_id, title,
theme_filter, period_label)`, `delete_conversation`,
`export_conversation_markdown`.

- Assistant messages may carry an `articles` key (evidence popover payload)
  — it rides through persistence untouched.
- Assistant messages may carry `kind: "notice"` (Phase 9.1/9.4) — an
  engine-failure notice, marked via `is_notice_response()`. Notices are
  excluded from prompt folding and from rating/evidence widgets; the retry
  affordance is still pending (Phase 9.4).
- `period_label` is the opaque preset label string (emoji included); stored
  verbatim. **Phase 9.3 restore:** a stale "🍂 Current Month (…)" label is
  re-anchored to the current month on load (prefix match), never silently
  downgraded to Last-30-Days.
- **Resolved scope persists (Phase 9.3):** `date_from`/`date_to` (exclusive
  upper bound, matching preset resolution) and `source_filter` ride with
  the thread; loading restores the exact window — including custom ranges
  (`sage_custom_start/end`) and the source selectbox (applied once the live
  source list is known). Widget keys are set directly on restore — plain
  session keys alone lose to widget state on the rerun.
- **Scope stamps (Phase 9.3):** every user/assistant message carries a
  `scope` dict (theme/period/bounds/source). Replies grounded in a scope
  different from the current one get a "🔭 Answered under a different
  scope" caption, and `fold_conversation()` tags earlier turns
  `[scope then: …]` in the prompt so scopes are never blended. Unstamped
  legacy threads fold unchanged.
- Auto-title: first user message, 50 chars; rename via the ✏️ popover in
  the conversations bar (Phase 9.6).
- **Auto-create on first turn (Phase 9.5):** the thread is saved BEFORE
  generation — the user turn survives a refresh, and judge/feedback rows
  carry a real `conversation_id` from the first reply. Auto-save after
  each reply. Messages carry UUIDs (`id`) that key the rating/correction
  widgets; a trailing engine-failure notice offers ↻ Retry (re-runs the
  last question in place, no duplicate turn — Phase 9.4).
- **Reply metadata persists (Phase 9.5):** `interpreted_question` (the
  condensed retrieval query, "🔎 Interpreted as" caption) and `pipeline`
  (deep-mode stage breakdown) ride on the assistant message and render in
  the history loop — they no longer vanish on the post-reply rerun.
- Export (Phase 9.6) carries the resolved window/source in the header and
  per-reply mode/scope footnotes.
- **Phase 9.6 polish:** ✏️ rename + 🔍 title-search popovers in the
  conversations bar; clickable starter prompts (widen scope to Full
  Archive); **suggested drill-downs** — `suggest_followups()` makes one
  cheap `SAGE_FOLLOWUPS` call per real reply and 2 chips render under the
  latest reply (persisted on the message; kill switch
  `sage_followups_enabled`); **run/rollup citation popovers** —
  `parse_reply_citations()` extracts `[Theme · Run date]` /
  `[Theme · Month YYYY-MM]` cites and an on-demand button fetches the
  exact Tier-2 briefs / Tier-3 rollups (Pillar D covers all three tiers;
  collapsed history never queries the database).
- Long threads are bounded at prompt time by `fold_conversation()` (§3),
  not at storage time — full history stays persisted and exportable.
- **Storage:** the native `sage_conversations` table is live (both
  migrations applied 2026-12-02; the 2 pre-existing threads backfilled
  from `sync_metadata` via `scratch/backfill_sage_conversations.py`).
  The `sync_metadata` fallback remains for pre-migration installs. Note:
  the old `sage_conversations_store` sync_metadata copy is now vestigial —
  if every native row were deleted, the list fallback would resurrect it.

---

## 7. Knobs (`get_sage_settings()`, config/settings.py)

| Key | Default | Meaning |
|---|---|---|
| `sage_tier3_enabled` | True | Tier-3 assembly kill switch (False = byte-identical pre-6.2) |
| `sage_tier3_block_char_limit` | 1200 | macro prose ceiling per rollup block |
| `sage_tier3_milestones_per_block` | 3 | rendered milestones per block |
| `sage_tier3_max_blocks_per_month` | 2 | relevance-fill cap per month |
| `sage_tier3_budget_share` | 0.6 | Tier-3 share of the older-tier budget |
| `sage_tier3_query_rollups` | 3 | rollups feeding the milestone-biased query |
| `sage_tier3_query_char_limit` | 600 | appended milestone-tail cap |
| `sage_deep_research_enabled` | True | deep-mode kill switch (UI toggle chooses per session) |
| `sage_deep_max_subqueries` | 3 | Scout output cap / retrieval fan-out |
| `sage_deep_max_revisions` | 1 | bounded fact-check revision loop |
| `sage_guard_enabled` | False | grounding guard armed (page-7 toggle) |
| `sage_strict_grounding` | False | guard-managed: strict mandate + temp cap 0.2 |
| `sage_exemplars_enabled` | True | few-shot block from graded replies |
| `sage_exemplar_max_chars` | 2500 | exemplar block budget |
| `sage_history_budget_enabled` | True | 9.1 kill switch (False = legacy unbounded verbatim fold) |
| `sage_history_char_budget` | 16000 | history content chars before older turns condense |
| `sage_history_verbatim_msgs` | 6 | trailing messages kept verbatim when condensing |
| `sage_condense_enabled` | True | 9.2 kill switch (False = raw question to retrieval) |
| `sage_condense_trigger_chars` | 100 | max latest-message length for the follow-up rewrite trigger |
| `sage_followups_enabled` | True | 9.6 suggested drill-down chips after each reply |

All merge key-filtered from `config/custom_settings.json` (Supabase-backed).

---

## 8. Evaluation & gates

> **Terminology.** Every gate in this section is an **evaluation gate** — a
> pass/fail quality verdict. The four passes in `core/classifier.py` are
> **classifier gates** (routing stages). Full vocabulary, inventory, and
> guardrails: [EVALUATION.md](EVALUATION.md).

- **Chat-time judge**: every grounded reply (both modes) is judged
  fire-and-forget → `sage_evaluations` (score + named unsupported claims),
  charted on Quality Evaluation. Judge failures are excluded, never zeros.
- **Macro eval harness**: `core/sage_eval.py` +
  `eval_sets/sage_macro_faithfulness.json` (8 multi-month questions).
  Arms: `legacy` (pre-6.2), `tier3` (fast, live defaults), `deep` (Phase 7
  pipeline). Each answer is judged against its own arm's context (judge
  truncation raised symmetrically to 60k).
  - `python -m core.sage_eval --eval-gate` — evaluation gate 6.2 (legacy
    alias `--gate`; faithfulness no-regression + chars/covered-month −30% +
    coverage ≥0.75 + ≥6 scored per arm).
  - `python -m core.sage_eval --eval-gate7` — evaluation gate 7 (legacy
    alias `--gate7`; deep faithfulness ≥ fast − 0.02, coverage ≥0.75, deep
    mean latency ≤60s, ≥6 scored/arm).
  - `python -m core.sage_eval --eval-gate8` — evaluation gate 8, kept for
    **historical comparison** (legacy alias `--gate8`); it snapshots to
    `sage_eval_latest`.
  - `python -m core.sage_eval --eval-gate9` — **evaluation gate 9, the
    shipping rule** (legacy alias `--gate9`; paired A/B with a 95% CI —
    block on regression, ship only on improvement; see §5.4). Snapshots to
    `sage_eval_gate9_latest`.
  - Verdicts render on page 7's **🚦 Shipping Gates** section. Eval rows
    never enter the rolling `sage_evaluations` baseline.
- **Paired A/B harness (Phase 11.1)**: `core.eval_ab` runs two
  configurations on the same questions and reports a per-question paired
  delta with a bootstrap 95% CI. `--preset sage` drives the three arms
  above (with optional `--overrides-a/--overrides-b` settings JSON);
  `--preset fts` drives retrieval, scored by the 10.4 metrics. Snapshot:
  `app_settings.eval_ab_latest`. Validate the instrument with
  `--preset selfcheck`. **Since 11.4 (2026-12-17) this is the shipping
  rule** via `--eval-gate9`.
- **Human calibration (Phase 11.2, PASSED 2026-12-17 on the reader
  basis)**: `core.sage_calibration` generated 60 Sage answers (Qwen 3.8
  Flash) and scores them on a 4-dimension 1–5 rubric. The pinned judge is
  **`qwen3.8-flash`, prompt `11.2-v9`**; it scores
  support/specificity/usefulness, while citation validity is a
  deterministic label-presence/reachability rule (`11.2-cite-v2`). The
  prompt evolved through v6–v9 against reader findings: verify claimed
  absences against the actual context terms (question text is not
  evidence), treat publication vs archive-entry dates as a one-point
  omission rather than a fabrication, restore correct refusals to 5,
  require named-system attribution, and reserve 5 for an answer that is
  concrete and grounded. cite-v2 ignores date-only markers, allows
  single-label 5s, and scores label-free answers N/A.
  A human reader scored **38 of 60 rows blind**; the gate is computed on
  `anchor.reader_verified_rows` only (the other 22 retain the LLM
  first-pass anchor and are excluded). Result: **κ 0.679 PASS** (κ branch),
  ρ 0.593, MAE 0.158, exact 84% — thin and ceiling-heavy, with the 22
  unread rows as holdout. Fill reader scores with `--score` or CSV
  export/import, `--fill-failures` to resume missing answers, `--rejudge`
  to retry judge rows (invalidates rows when the model or prompt changes;
  paced via `--rejudge-interval`), and `--analyze` for quadratic-weighted
  κ / Spearman. An LLM-only anchor is reported but never snapshotted.
  Sheet: `eval_sets/human_calibration.json`; snapshot:
  `app_settings.sage_calibration_latest`.
- **Answerability metrics (Phase 11.3)**: `python -m core.sage_answerability
  --gate` runs over an existing answer sheet (no new chats) and measures
  **citation precision** (extracted claims vs the exact cited block/article
  entry), **citation recall**, **refusal accuracy** on verified-absent
  questions, plus deterministic checks for malformed URLs, placeholder
  labels, corpus-scope date windows, theme reachability, and
  first-appearance risks. Gate: citation precision ≥0.9 and refusal
  accuracy ≥0.8. The support verdicts are a pre-verdict — the audit sheet
  at `scratch/answerability_11_3_audit.md` is for a human spot check.
  Snapshot: `app_settings.sage_answerability_latest`.
- **Citation-support evaluation gate (Phase 10.3, PASSED 2026-12-11)**:
  `python eval_citation_support.py` — 18 questions (8 macro + 10
  entity/number), extracts each reply's atomic factual claims with their
  citations as written, resolves every citation to the exact evidence the
  reply saw (passage excerpt / teaser brief / Tier-2 block / Tier-3 rollup /
  rollup milestone lines / compound `[A; B]` cites), judges support via the
  EVALUATE route (the judge sees the question AND the reply), and verifies
  cited-chunk offset integrity. Writes a 50-claim stratified human-check
  audit sheet to `eval_sets/citation_support_10_3_audit.md`; the evaluation gate is
  ≥0.9 supported AFTER the human check (judge verdicts are pre-verdicts).
  Uncited factual claims and non-resolving citations count as unsupported
  in the pre-verdict. **Human-check standards (2026-12-11):** (1) supported
  requires question-relevant support — a backed fact whose link to what was
  asked is dropped counts against, but explicitly-framed scope/contrast
  evidence in a partial answer IS a stated link; (2) **per-fact-within-the-
  reply** — a Direct Answer sentence whose fact is cited elsewhere in the
  same reply is supported (automating this resolution is a 10.4 refinement).
  Final: run 5 pre-verdict 95.3% all / 98.8% cited-only; human check
  **48/50 = 96.0% PASS**. Snapshot: `app_settings.citation_support_latest`.
  10.4 upgrades: per-fact inheritance is automated (`apply_per_fact` — an
  uncited claim whose fact tokens appear in a cited claim or its evidence
  inherits the citation, marked on the sheet), and the judge returns a
  claim-level `relevant` flag (`relevance_rate` reported alongside).
- **Passage retrieval eval (Phase 10.4)**: `python -m core.retrieval_eval_10_4`
  — 88 questions stratified entity/conceptual/temporal/multi-hop/unanswerable
  (`eval_sets/retrieval_passage_10_4.json`), gold article AND passage labels
  (copy-aware families; unanswerables verified absent and excluded from
  averages). Metrics: Recall@10 / nDCG@10 / MRR at both levels. Arms:
  `hybrid` (runtime; passage recall is STRICT — the attached best passage
  must be gold) and `passage-scan` (the global `match_article_chunks`
  instrument). Evaluation gate (`--gate`): regression guard vs the recorded baseline
  (eps 0.02); the initial 0.85/0.65 targets are aspirational after the
  2026-12-11 recalibration (baseline: scan passage Recall 0.657 / nDCG
  0.547; structural ceilings documented in ROADMAP_V2). Snapshot:
  `app_settings.retrieval_eval_10_4_latest`.

---

## 9. Extension guide (where to change what)

| Change | Touch | Tests to run |
|---|---|---|
| Persona / citation format | `SAGE_SYSTEM_PROMPT` (sage_agent.py) | `tests/test_sage_agent.py` |
| Conversation fold / follow-up condensation | `fold_conversation` / `condense_question` (sage_agent.py) | `tests/test_sage_agent.py`, `tests/test_sage_pipeline.py` |
| Context assembly / tiers / budget | `build_wiki_context` + helpers (sage_agent.py) | `test_sage_agent.py` |
| Passage evidence / excerpts (10.3) | `core/retrieval.py` (`_attach_passages`), `_render_article_section` + duplicate guard (sage_agent.py), `best_chunks_for_articles` (supabase_client.py) | `tests/test_retrieval.py`, `tests/test_sage_agent.py`, `tests/test_sage_pipeline.py` |
| Pipeline stages / prompts / degradation | `core/sage_pipeline.py` | `tests/test_sage_pipeline.py` |
| Agent routing / models | gateway `_default_routing_config` + contracts enum | `tests/test_gateway_sage_tasks.py` |
| Spans / trace attributes | `tracing.pipeline_span` call sites | `tests/test_gateway_tracing.py` |
| Chat UI / toggle / captions | `pages/11_Sage.py` | compile + manual smoke |
| Archive browser / rollups UI | `pages/5_History.py` | compile + manual smoke |
| Conversation persistence | `core/sage_conversations.py` | `tests/test_sage_conversations.py` |
| Eval arms / evaluation gates | `core/sage_eval.py` | `tests/test_sage_eval.py` |
| Improvement loop (exemplars / guard / ratings) | `core/sage_exemplars.py`, `core/sage_guard.py`, `sage_reply_feedback` methods | `tests/test_sage_exemplars.py`, `tests/test_sage_guard.py` |

Rules of the road: no deterministic fallback for any Sage task; links only
verbatim from stored data; per-stage degradation never fatal (except the
Analyst, which surfaces a notice); keep the `response`/`provenance` return
contract; new session keys stay `sage_*`; new pages must be registered in
`_NAV_GROUPS` (a test enforces coverage). **After any assembly/prompt change,
run `python -m core.sage_eval --eval-gate8` before shipping** — the standing
regression gate against the live baseline (§5.4). Full vocabulary and inventory: [EVALUATION.md](EVALUATION.md).