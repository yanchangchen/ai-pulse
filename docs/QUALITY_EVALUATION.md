# Quality Evaluation

> **Scope & naming.** This page documents the **run-quality evaluator** (the 7 run metrics plus the chat-time Sage faithfulness judge), the page-7 execution model, and in-app/automatic remediation. For the full map of every evaluation approach, evaluation gate, and guardrail — implemented and planned — see [EVALUATION.md](EVALUATION.md). "Gate" in the Classification Mode tab below means a **classifier gate** (a routing pass in the 4-pass waterfall), not an evaluation gate.

The evaluation suite (`core/evaluator.py`) runs **7 automated checks** to ensure news summaries and theme classifications remain accurate, faithful, and non-repetitive over time.

## Execution Architecture

- **3 Concurrent LLM Judges**: Run inside a `ThreadPoolExecutor` (3 workers), each routed
  through the **Model Gateway** (`TaskType.EVALUATE` — DeepSeek-first, Qwen Cloud then
  Gemini fallback, no deterministic fallback), so a single provider's quota outage no
  longer disables them:
  - *Categoriser Judge* (fresh theme re-classification sample)
  - *Faithfulness Judge* (fact-checking summary claims against source articles)
  - *Uniqueness Judge* (pairwise summary overlap across themes and runs)

- **4 Sub-Millisecond Deterministic Judges**: Zero-cost rule-based checks running alongside:
  - *Grounding Judge* (citation matching)
  - *Structural Compliance Judge* (section, sentence, and list formatting bounds)
  - *Coverage Judge* (source article recall)
  - *Temporal Coherence Judge* (week-over-week summary evolution tracking)

## Judge Failure Semantics

LLM judge calls that error out or return unparseable responses are **excluded** from the
metric and counted in `raw_metrics` (`infra_errors` / `parse_failures` / `unmatched` /
`failed_pairs`) — never scored as zeros. A Qwen Cloud outage must not masquerade as mass
hallucination (faithfulness) or as perfectly distinct summaries (uniqueness). A judge that
could score nothing at all is marked `skipped`; the Score History chart renders skipped
points as gaps instead of the persisted 1.0 placeholder.

## Judge Metrics

| Metric | Judge Type | What It Checks | Technical Method | Target |
|---|---|---|---|---|
| **Categoriser Accuracy** | LLM-as-Judge | Are articles being sorted into the right themes? | Re-classifies a stratified sample via LLM, compares against active assignments. | ≥ 80% |
| **Faithfulness Score** | LLM-as-Judge | Are summaries truthful without hallucination? | Extracts claims from bullet points, fact-checks against source articles. | ≥ 80% |
| **Sage Faithfulness** | LLM-as-Judge (chat-time) | Are Sage chat answers grounded in the context they received? | Each successful reply is judged against the exact wiki/article context it was given; one `sage_evaluations` row per reply (Phase 2 evaluation baseline). | ≥ 80% |
| **Uniqueness Score** | Hybrid Heuristic + LLM | Are summaries distinct across themes/runs? | Jaccard/cosine text overlap filtering; LLM pairwise judge for ambiguous bands. | ≥ 80% |
| **Grounding Score** | Deterministic | Do "Further Reading" links point to real articles? | Cross-references cited titles/links against the input source set. Reports *Skipped* (not a vacuous 100%) when a run has no persisted citations — requires `supabase/migrations/07_further_reading.sql`. | 100% |
| **Structural Compliance** | Deterministic | Is the summary properly formatted? | Validates 5 mandatory sections and sentence count bounds (3–7) on prose. Sections absent from a legacy schema are skipped, not failed. | 100% |
| **Coverage Score** | Deterministic | Did the summary capture key information from all articles? | Source article title/entity token recall across the generated summary's **narrative sections only** (`_NARRATIVE_SECTION_KEYS` — metadata such as the 4.1 `skipped_articles` title payload must never count as prose, or the backlog list inflates recall). | ≥ 70% |
| **Temporal Coherence** | Deterministic | Is the summary updating week-over-week? | Compares active summary against past runs to flag stale text repetition. | ≥ 75% |

## Sage Faithfulness (chat-time judge, Phase 2 evaluation baseline)

Unlike the judges above, the Sage faithfulness judge is **not part of the evaluation run** — it
fires per reply. `record_sage_faithfulness()` (`core/evaluator.py`) is called from the Sage page
right after each successful reply (engine failures and quota notices are skipped): the
context string and the answer coexist only at that moment, so the judge runs right there,
fire-and-forget on a daemon thread (the `llm_calls` pattern — never blocks or fails the chat it
observes, availability-gated so offline runs stay quiet). One cheap `TaskType.EVALUATE` call
scores the answer against the supplied context; only *successful* judgments insert a
`sage_evaluations` row — judge outages skip the row rather than scoring zero, so a judge outage
never masquerades as mass hallucination in the trend chart. The Quality Evaluation page renders
the rolling mean, per-reply score history, and recent unsupported claims from this table. It is
the Phase 2 baseline: per the recorded sequencing decision there is no pre-2.1 baseline, so
Phase 3 retrieval changes get measured against the post-2.3 batch that accumulates here.
Requires `supabase/migrations/13_sage_evaluations.sql`.

**Mode tagging (Phase 7):** rows carry `answer_mode` (`fast` | `deep`; NULL = legacy
"untagged"), passed by the Sage page per reply. Deep-mode replies are judged against the
pipeline's *rebuilt* context, not the fast-path one. The page offers a mode filter plus
per-mode rolling means, so the pre-checked deep population can be compared against the fast
one (evaluation gate 8 will use this split). The insert retries without the column
pre-migration (`supabase/migrations/18_sage_evaluations_mode.sql`).

**Sage grounding guard (Phase 8.2):** a 🛡️ toggle next to the auto-remediation
toggle arms `core/sage_guard.py` — after every chat-time judgment it re-checks the
rolling baseline (last 20, shared `rolling_sage_faithfulness`): below 80% (≥10
judgments) it engages `sage_strict_grounding` (cite-or-drop mandate + temperature
cap 0.2 in both Sage modes); at ≥85% it auto-reverts (hysteresis). Actions audit to
`app_settings.sage_grounding_state`; a status card shows the active/last action.
Disabled by default. **Judge signal fix:** `EVAL_SAGE_CONTEXT_CHARS` raised
8000 → 60000 — the 8k prefix systematically scored recent citations unsupported
(contexts are chronological-ascending, evidence last), depressing the live baseline.

**Deep-research pipeline activity:** a page section reads the durable `llm_calls` log
(`get_recent_llm_calls`, the three `sage_*` agent task types) and shows deep-reply count,
revision rate (Analyst ran twice per correlation id), mean pipeline latency, and stage
failure rate. Per-reply flag details stay in the Sage page's Pipeline-detail expander and
Langfuse. Controlled before/after evaluation gates (6.2/7) render on the Eval Sets page, not here.

## In-App Remediation

When scores fall below threshold, users fix issues directly in the UI — no backend code edits needed:

1. **⚡ 1-Click "Apply All Suggested Keywords"** — When Categoriser Accuracy is low, the evaluation engine identifies missing high-signal keywords. Click to add them with disk persistence.

2. **🎛️ Theme Keyword Manager** — Add new keywords with customizable weights (1–3) or remove weak keywords for any theme. Persists to `config/custom_keywords.json` and hot-reloads the classifier.

3. **⚙️ Faithfulness & Summariser Tuner** — Adjust temperature, max tokens, and toggle strict anti-hallucination grounding mode. Persists to `config/custom_settings.json`.

4. **📌 Watchlist Term Suggestions** — Surfaces high-signal terms missing from the theme keyword sets; click Apply to map each term into the matching theme's keywords (weight 2, persisted to custom keywords), closing the suggestion loop. Suggestions are deduplicated against existing theme keywords and active `keyword_suggestions` rows before they are stored.

Suggestions persist to the `keyword_suggestions` Supabase table (run `supabase/migrations/03_keywords.sql` once to create it). Set `LLM_DEBUG=1` in `.env` to dump prompts and raw responses for debugging.

Grounding and Structural Compliance read the persisted `further_reading` column — run
`supabase/migrations/07_further_reading.sql` once on existing deployments.

## Auto-Remediation (opt-in, bounded, reversible)

The **"🤖 Auto-apply remediations"** toggle on the Quality Evaluation page closes the
evaluate → remediate loop (`core/auto_remediation.py`, persisted in
`custom_settings.json` as `auto_remediation_enabled`):

| Trigger | Action | Bound |
|---|---|---|
| Faithfulness < threshold | Strict anti-hallucination mode ON, temperature → 0.1 | Never raises temperature back |
| Coverage < threshold | `max_tokens` += 500 | Hard cap 2500 |
| Per-theme classifier < threshold | Apply evaluation keyword suggestions | ≤ 5 terms/theme/round, weight ≤ 2 (weight-3 stays human-approved), one experiment per theme at a time |

**Rollback**: each keyword apply is recorded in `data/auto_remediation_state.json` with the
theme's baseline score. On the next evaluation, a theme whose score *dropped* below its
baseline has the auto-applied terms removed, and that theme is skipped in the same round's
apply pass (no oscillation). Skipped judges produce no signal, so pending experiments wait.

Every action (applied or rolled back) is recorded in the evaluation's `raw_metrics`
(`auto_remediation` key) and persists to Supabase for audit. Remediations take effect at
runtime — keyword and settings writes go through the same hot-reload paths as the manual
UI controls.

## Page 7 Execution Model

Runs are **user-triggered on-demand**. The ISO-week-guarded background thread
(`core/weekly_evaluator.py`) exists, but `maybe_start_weekly_evaluator()` is currently a
no-op.

### Runner, checkpointing & crash-safe resume

- Evaluations run on the **`EvaluationRunner` worker** (`core/eval_controller.py`,
  `sys._aipulse_eval_state` — survives page navigation/reruns) with every successful judge
  item checkpointed to `data/evaluation_checkpoint.json` (atomic writes; only *successful*
  judgments are cached — failures retry on resume; faithfulness keys by
  `(run_id, item_id)`).
- The page offers **Pause/Resume/Discard**; resume replays cached items and pins the
  original run set/config (`set_run_ids` at start).
- If the final `quality_evaluations` insert fails, the finished report sits in the
  checkpoint and the worker retries every `EVAL_DB_RETRY_SECONDS` (status `awaiting_db`)
  until the DB recovers or the user pauses; `mark_completed` (status write, then file
  delete) is the double-insert guard.
- The `awaiting_db` banner shows the **actual insert error** (`EvalControl.set_db_error`,
  fed by `insert_quality_evaluation(on_error=...)`) so a schema mismatch is diagnosable
  from the UI instead of hiding behind a generic retry loop.

### 🧠 Judge Model selector

The page's **🧠 Judge Model** selector (`EVALUATION_JUDGE_MODELS` in `config/settings.py`)
pins every LLM judge call to ONE gateway model via `AITaskRequest.preferred_model` (no
cross-model fallback; unknown/unconfigured model falls back to default routing with a
WARNING) so scores stay comparable across evaluations; the choice is recorded in
`raw_metrics.judge_model`.

### Failure surfacing

Judge infra failures are **excluded from scores** (counted in `raw_metrics`), skipped
judges render as chart gaps, and the grounding/structural judges need
`supabase/migrations/07_further_reading.sql`.

### Pending keyword suggestions

A standing "Pending keyword suggestions" section re-surfaces every pending
`keyword_suggestions` row (from evaluations AND the classifier's heuristic
auto-improvement) with Apply/Dismiss buttons (`update_keyword_suggestion_status()` in
`core/quality_schema.py`) — the one-time result panel is session-only, this section is the
durable surface.

**Per-term selection**: every suggestions panel (fresh theme keywords, fresh
watchlist, pending theme groups, pending watchlist) carries a "Terms to act
on" multiselect defaulting to all terms, with "⚡ Apply selected" / "✖ Dismiss
selected" buttons — individual terms can be rejected without dismissing the
whole batch. Fresh-panel dismissal matches rows by term
(`update_keyword_suggestion_status_by_terms`, which takes a `kind`);
pending-panel actions use row ids.

### Tuner persistence

The Faithfulness & Summariser Tuner and the auto-remediation state persist through
`config/custom_settings.json` / `data/auto_remediation_state.json`, both **Supabase-backed**
via the `app_settings` table so they survive app restarts and Streamlit Cloud redeploys —
see [docs/CONFIGURATION.md](CONFIGURATION.md#summariser-tuner-settings--configcustom_settingsjson).
