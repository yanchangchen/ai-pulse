# Evaluation, Guardrails & Gates

**The single reference for how AI Pulse measures quality, what protects it at runtime, and which gates must pass before shipping.**

This page is the map. It does not replace the deep-dive docs:

| For | Read |
|---|---|
| Run-quality judges, page 7 execution model, remediation | [QUALITY_EVALUATION.md](QUALITY_EVALUATION.md) |
| Sage assembly, deep pipeline, gate 8 shipping rule, knobs | [SAGE.md](SAGE.md) |
| The 4-pass classification waterfall | [ARCHITECTURE.md](ARCHITECTURE.md#the-4-pass-waterfall-coreclassifierpy) |
| Planned phase deliverables and sequencing | [ROADMAP_V2.md](ROADMAP_V2.md) |

---

## 1. Canonical vocabulary (read this first)

Three different things in this codebase have historically been called "gate". They are not interchangeable.

| Term | What it is | Examples |
|---|---|---|
| **Classifier gate** | One **routing pass** in the 4-pass classification waterfall. Every article visits these in order; the first confident match wins. It is not a pass/fail quality verdict. | classifier gate 1 (keywords), classifier gate 2 (TF-IDF), classifier gate 3 (LLM), classifier gate 4 (heuristic) |
| **Evaluation gate** | A **quality gate with a pass/fail verdict**, run by an evaluation harness on a question set. It compares two configurations (or the current code against a recorded baseline) and snapshots the result. | evaluation gate 7 (deep vs fast), evaluation gate 8 (standing regression), evaluation gate 9 (paired A/B shipping gate) |
| **Guardrail** | A **runtime self-protection**: it changes behaviour automatically when a measured signal crosses a threshold, and can revert. Not a ship/no-ship decision. | Sage grounding guard, auto-remediation, budget/latency caps |

Related terms:

- **Kill switch** — a settings flag that restores the previous path immediately (`passage_retrieval_enabled`, `hybrid_retrieval_enabled`, etc.). Every new retrieval/prompt/assembly path ships behind one.
- **Judge** — the scoring component inside an evaluation: an LLM-as-judge or a deterministic check.
- **Snapshot** — the persisted run record in `app_settings` (and often `llm_calls`) that a gate verdict and the Eval Sets page read.
- **Pair** — the same question answered under two configurations in one run, so the comparison is same-day and same-archive.

**Naming rules for new docs, code comments, and PR descriptions:**

1. Write **"classifier gate N"** only for the four waterfall passes.
2. Write **"evaluation gate N"** for every pass/fail quality gate.
3. Write **"guardrail"** for automatic runtime protection, and **"kill switch"** for the revert flag.
4. Never write a bare "gate" — say which kind.

> **Compatibility note (2026-12-14).** Existing persisted keys (`gate_1_keyword`, `gate_stats_history`, snapshot arm `gate8`, `gate_passed`) keep their names for data compatibility. User-facing docs and CLI now use the explicit terms. The CLI accepts both spellings: `--eval-gate7` is the preferred form, `--gate7` remains a legacy alias. Gate numbers are inherited CLI-arm names: 6.2, 7 and 8 match their originating phases; the planned **9** continues the sequence (it is introduced in Phase 11.4, not Phase 9). There is no evaluation gate 1–6 — the earlier gates are named by phase/harness (Phase 3 retrieval gate, Phase 4 capacity/ranking gates, Phase 5 hybrid gate).

---

## 2. Classifier gates (routing, not quality)

For contrast, these are the four **classifier gates** in `core/classifier.py`. They route each article to a theme; none of them has a pass/fail quality verdict.

| Classifier gate | Stage | Method |
|---|---|---|
| **Classifier gate 1** | Keywords | Weighted keyword matching (integer weights 1–3); highest score wins. Deterministic. |
| **Classifier gate 2** | TF-IDF | Cosine similarity against synthetic theme documents (`core/tfidf_classifier.py`). Sub-millisecond. |
| **Classifier gate 3** | LLM | Gateway classification with fallback + provenance; cross-run cache hits tallied in `gate_3_cache_hits`. |
| **Classifier gate 4** | Heuristic | `find_closest_theme()` relaxed soft match for articles that missed the first three. |

- **Deterministic mode** skips classifier gate 3. The UI suggests switching when classifier gate 3 (LLM) catches <5% of articles for five consecutive runs (`gate3_auto_disable_threshold`).
- Counts persist in `app_settings.gate_stats_history` (last 20 runs) and render on page 7 as **Latest Classifier Gate Stats**.
- Ranking (Phase 4.6) uses a `gate_confidence_weight` bonus derived from the classifier-gate mix; Supabase-restored articles carry no gate and are neutral.
- Implementation detail: [ARCHITECTURE.md](ARCHITECTURE.md#the-4-pass-waterfall-coreclassifierpy).

**There is no classifier gate 5 or higher, and classifier gates 1–4 are unrelated to evaluation gates 6.2/7/8/9.**

---

## 3. Evaluation approaches (implemented)

### 3.1 At a glance

| # | Evaluation | What it measures | Runs at | Harness / entry point | Result surface |
|---|---|---|---|---|---|
| 1 | **Run-quality judge suite** | Theme sorting, summary faithfulness, uniqueness, grounding, structure, coverage, temporal coherence | On demand (page 7) | `core/evaluator.py` + `core/eval_controller.py` | `quality_evaluations`, page 7 |
| 2 | **Sage chat-time faithfulness** | Whether each reply is grounded in the context it actually received | Every grounded reply | `record_sage_faithfulness()` (`core/evaluator.py`) | `sage_evaluations`, page 7 |
| 3 | **Sage macro eval** | Faithfulness / coverage / cost / latency of the fast and deep Sage paths | Manual | `python -m core.sage_eval` | `app_settings.sage_eval_latest`, Eval Sets |
| 4 | **Retrieval hit-rate eval** | Recall@10 of the 24-question labelled set | Manual | `python -m core.retrieval_eval` | `app_settings.retrieval_eval_latest`, Eval Sets |
| 5 | **Passage retrieval eval** | Article and passage Recall@10 / nDCG@10 / MRR on 88 stratified questions | Manual | `python -m core.retrieval_eval_10_4` | `app_settings.retrieval_eval_10_4_latest`, Eval Sets |
| 6 | **Citation-support eval** | Whether each atomic claim is supported by the evidence the reply saw | Manual | `python eval_citation_support.py` | `app_settings.citation_support_latest`, audit sheet |
| 7 | **Content-extraction eval** | Full-text extraction yield, failure taxonomy, fetch latency, robots compliance | Manual | `python eval_content_extraction.py` | Printed / JSON report |
| 8 | **Capacity eval** | Coverage and processed fraction under different article caps | Manual | `python eval_capacity_gate.py` | `scratch/eval_4_4_results.json` |
| 9 | **Ranking eval** | Which articles are fed: source diversity, duplicates, age, overlap | Manual, deterministic | `python eval_ranking_gate.py` | `scratch/eval_4_6_results.json` |
| 10 | **Paired A/B harness** | Mean paired difference between configs A and B, bootstrap 95% CI, win rate | Manual | `python -m core.eval_ab` | `app_settings.eval_ab_latest` / `eval_ab_selfcheck_latest` |
| 11 | **Story-cluster pair eval** | Precision/recall of story assignment on 100 stratified hand-labelled article pairs | Manual | `python -m core.story_eval` | `app_settings.story_eval_latest`, Eval Sets |

### 3.2 Run-quality judge suite (7 metrics)

Three LLM judges (Categoriser, Faithfulness, Uniqueness) run concurrently through the gateway (`TaskType.EVALUATE`), plus four deterministic checks (Grounding, Structural Compliance, Coverage, Temporal Coherence). Judge failures are **excluded from the metric**, never scored as zeros; a judge that can score nothing is marked `skipped`. Full metric table and page-7 execution model: [QUALITY_EVALUATION.md](QUALITY_EVALUATION.md).

### 3.3 Sage chat-time faithfulness

One `TaskType.EVALUATE` call per grounded reply, fire-and-forget on a daemon thread. Only successful judgments insert a `sage_evaluations` row. The rolling mean of the last 20 judgments feeds the grounding guard and is one of the two baselines evaluation gate 8 defends. Rows carry `answer_mode` (`fast` / `deep`) so the two paths can be compared. Judge context truncation is `EVAL_SAGE_CONTEXT_CHARS = 60000` (raised from 8000 in Phase 8 after the 8k prefix systematically scored recent citations unsupported).

### 3.4 Sage macro eval (`core/sage_eval.py`)

Eight multi-month questions from `eval_sets/sage_macro_faithfulness.json`. Three arms:

- `legacy` — pre-6.2 assembly (`sage_tier3_enabled=False`), byte-identical control.
- `tier3` — live fast-path defaults.
- `deep` — Phase 7 Scout → Analyst → Fact-Checker pipeline.

Each answer is judged against **its own arm's** assembled context. Eval rows never enter the rolling `sage_evaluations` baseline. Cost: 8 questions × 2 arms × (1 chat + 1 judge) = 32 LLM calls per side-by-side run.

### 3.5 Retrieval evals

- **Hit-rate eval** (`core/retrieval_eval.py`): 24 curated questions (`eval_sets/retrieval_hit_rate.json`), Recall@10 at article level; dense and hybrid arms; optional `--gate` side-by-side.
- **Passage eval** (`core/retrieval_eval_10_4.py`): 88 questions stratified entity 37 / conceptual 11 / temporal 17 / multi-hop 10 / unanswerable 13 (`eval_sets/retrieval_passage_10_4.json`). Gold **article and passage** labels; copy-aware families. Metrics at both levels. Arms: `hybrid` (runtime, strict attached-passage) and `passage-scan` (global `match_article_chunks` instrument). Unanswerables are verified absent and excluded from averages.

### 3.6 Citation-support eval (`eval_citation_support.py`)

18 questions (8 macro + 10 entity/number). Extracts each reply's atomic factual claims with their citations as written, resolves every citation to the exact evidence the reply saw, judges support through the EVALUATE route, and verifies chunk offsets. Writes a 50-claim stratified human-check sheet to `eval_sets/citation_support_10_3_audit.md`. Judge verdicts are **pre-verdicts**; the gate is the human-checked rate. 10.4 upgrades: per-fact inheritance (`apply_per_fact`) and a claim-level `relevant` flag (`relevance_rate`).

### 3.7 Component evals

- **Content extraction (10.1):** per-source yield, failure taxonomy, fetch p95, robots violations.
- **Capacity (4.4):** same-pool arms A/B/C (cap 12 vs cap 50 vs cap 50 + longer snippets); deterministic coverage judge.
- **Ranking (4.6):** same-pool deterministic before/after; no LLM calls, because ranking changes *which* articles are fed, not capacity.

### 3.8 Paired A/B harness (11.1, `core/eval_ab.py`)

The instrument behind Phase 11's measurement-validity claim. A and B run on the **same question set**, with R replicates ("seeds") each; replicates are averaged within `(question, arm)` and the difference is taken **per question**. The reported interval is a percentile bootstrap over **questions** (paired resampling, 2000 iterations), so it speaks to generalising across the question population rather than run-to-run noise alone. Rows with a failed arm are **excluded**, never scored as zero.

Two presets ship today:

- `fts` — runtime retrieval, one FTS query mode vs another, scored by the 10.4 article/passage metrics. Deterministic, so the default is one seed.
- `sage` — `tier3` / `legacy` / `deep` answer arms with optional `get_sage_settings` overrides, scored by the chat-time faithfulness judge. Three seeds by default; the gateway exposes no seed parameter, so repeats measure sampling noise rather than a fixed seed.

The **self-check** is the 11.1 deliverable gate. It runs the production `analyze()` path on the recorded 10.4 score spread (or a seeded synthetic vector offline):

- **A/A:** 200 null trials; the false-positive rate (CI excludes zero) must be **<10%**.
- **Power:** 20 trials with an injected **5% relative degradation**; detection must be **≥80%**.

A/A uses more trials than the power check because 20 trials cannot distinguish a true 5% rate from the 10% bound (Binomial(20, 0.05) yields ≥2 positives 26% of the time). The self-check is a gate on the **instrument**, not on a product change.

**Shipping semantics (permanent rule since 11.4, 2026-12-17):** a paired run reports `b_improved`, `b_regressed`, or `no_detectable_difference`. A significant regression blocks. A significant improvement supports shipping. `no_detectable_difference` is not evidence of improvement — do not flip a default on it. `python -m core.sage_eval --eval-gate9` implements the rule; gate 8 stays available for historical comparison.

### 3.9 Human calibration (`core/sage_calibration.py`, 11.2)

The judge is an instrument, so it is checked against a human reader. `--generate` samples **60 Sage answers**: every macro-faithfulness question under both arms (8 fast + 8 deep), 34 stratified answerable retrieval questions (entity 15 / conceptual 5 / temporal 8 / multi-hop 6), and 10 verified-absent questions whose correct behaviour is a refusal. Each answer is scored on a four-dimension **1–5 rubric**:

| Dimension | What it asks |
|---|---|
| `support` | Every factual claim is backed by the evidence shown |
| `specificity` | Concrete names, numbers, dates and details |
| `citation_validity` | Citations resolve to evidence that supports the claim |
| `usefulness` | Directly answers the question at the right scope |

The **judge is pinned**: `qwen3.8-flash` (switched 2026-12-17 from `gemini-3.5-flash-lite`, which could not follow the compensating rules), prompt version `11.2-v9`, temperature 0.1, no cross-model fallback. The LLM scores **support, specificity and usefulness**. **Citation validity is deterministic** (`11.2-cite-v2`): labels are extracted, matched against the full context, and scored by presence/reachability. This split was forced by a real finding — the pinned small model reliably claimed "no citations" on answers with dozens of `[Theme · Date]` labels, while Qwen 3.8 Flash read them correctly; label validity is a string check, not a judgment call. `v6` adds the 2026-12-15 findings as rules: before endorsing an answer that claims the evidence *lacks* something, the judge must find the distinctive terms in the context (supported ≤2 if they are present); a later "first-appeared" date when an earlier-dated mention exists is a factual error; and correct refusals get a stable policy (support 5 if the absence statement is accurate; usefulness 4 with context, 3 when bare, 2 if the absence claim is false). `cite-v2` excludes date-only markers (`[Month …]`, `[Run …]`, `[Milestone: …]`) from the checklist, allows a single reachable label to score 5, and scores label-free answers **N/A** instead of 2. Claim-level citation support stays in 11.3, as does theme-level reachability (a label whose content sits under a different theme bucket). Prompt iterations after the first human pass: `v7` restores correct refusals to 5 and softens the first-appearance rule to a one-point omission (publication vs archive-entry date); `v8` adds question-is-not-evidence, named-system attribution, and a sharper 4-vs-5 anchor, but its earlier-class check over-fires; `v9` keeps v8's wins and drops that check.

The judge sees the **full context the answer saw** (up to 40k chars, the assembly budget). The reader gets a 12k tail excerpt plus the same deterministic `citation_check` list, so the sheet can be scored without reading 40k chars by hand. The sheet is `eval_sets/human_calibration.json` (git-tracked); human scores start null and are filled by `--score` or the CSV export/import path. `--fill-failures` regenerates only failed/empty answers; `--rejudge` retries judge scoring (skipping rows already judged by the current model **and** prompt version, preserving a prior score when a call fails). Unscored answers and judge failures are excluded from agreement, never scored as zeros.

Agreement is **quadratic-weighted Cohen's κ** on the rounded overall score (per-dimension κ too) and **Spearman** rank correlation on the same scores. Gate: at least 30 paired answers and **κ ≥ 0.6 OR Spearman ≥ 0.7**. Below the threshold the documented action is to revise the rubric/prompt before trusting any gate. Snapshot: `app_settings.sage_calibration_latest`.

**Interim recorded state (2026-12-15): LLM first-pass anchor — not a human calibration.** Claude (Opus 5) read all 60 answers, grepped every disputed claim against the per-row evidence, and applied its scores to the `human` columns under an explicit `anchor` label in the sheet (Option B: judge-vs-second-LLM-reader). 12 rows were scored independently (5 false-claim/misattribution/placeholder finds the judge rated 5/5/5/5; 7 rows covering the deterministic-rule artifacts and the refusal-scoring inconsistency); the other 48 were confirmed on read and mirror the judge. Recorded agreement — **inflated by that self-mirroring, so it is an upper bound**: overall κ = **0.522** (κ branch FAIL) but Spearman = **0.711** (ρ branch PASS), so `--analyze` prints **GATE: PASSED** under the OR rule with `revise_rubric = false`. That pass is an artifact and must not be read as calibration; it is not stamped to `app_settings`. Per-dimension κ: support **0.111**, usefulness 0.472, citation_validity 0.595, specificity 0.879. The support collapse is systematic: the judge endorses **absence claims** ("first appeared X", "context does not mention Y") without searching the context it was shown. Fixes landed in the same change: `11.2-v6` prompt (verify the specific terms before endorsing a not-in-context answer; earlier-dated entry check for "first-appeared" claims; stable refusal policy — see §3.9) and `11.2-cite-v2` (exclude date-only markers, allow single-label 5s, treat a label-free answer's citation validity as N/A rather than 2; theme reachability deferred to 11.3).

**Post-fix record (2026-12-15, after `--rejudge` on all 60 rows).** The revision moved the instrument materially: support κ **0.111 → 0.664**, usefulness κ **0.472 → 0.682**, specificity κ 0.879 → 0.670 (the v5 figure was inflated by the judge and the anchor both scoring refusals identically), citation κ 0.436 with MAE 0.05 and 96% exact — two rows of sixty; that low κ is the prevalence paradox of quadratic-weighted kappa with near-identical marginals, not disagreement. Overall κ **0.671** (pass) / ρ **0.592** (fail): the OR rule passes on the κ branch, the anchor is still an LLM, and the snapshot remains suppressed. To keep this comparison about judge quality rather than rubric drift, the anchor was reconciled to the new rubric in exactly two places — deterministic citation, and the v6 refusal P/U policy — with every change logged in the sheet's `anchor.reconciliation`. **Genuine judge misses remaining under v6** (reader scores lower): `macro-deep-m06` (Lockdown Mode cited under the wrong theme bucket; theme reachability is 11.3), `retrieval-n01` (fabricated corpus-date-range claim; v6 covers absence about *content*, not about the corpus window), `retrieval-n07` (literal `[Theme · …]` placeholder label in the answer body). **New 11.3 item:** `retrieval-t16` — the first-appearance rule can over-trigger when the question's wording (BioHub's ESM lineage) matches an earlier entry about a related-but-different model (ESM-1/2/3 vs ESM-C); the judge scored 2 where the reader scored 5. Operational note: the judge provider rate-limits bursts (18 rapid calls, then 42/42 `infra_error`); `--rejudge` now paces calls (`REJUDGE_INTERVAL_SECONDS = 4.0`, `--rejudge-interval`) and resumes by skipping rows already on the current prompt version. **Human ratings are still outstanding**: scoring via `--score` or a filled CSV overwrites the anchor per row, and `--analyze` on a human-validated sheet is the real gate. Artifacts: `data/human_calibration_shortlist.csv` (the 12 rows, evidence excerpts included), `data/calibration_claude_first_pass.json`, sheet `anchor` block, pre-anchor backup at `data/human_calibration.sheet-backup-2026-12-15.json`.

**Human calibration record (2026-12-17) — gate PASSED on the reader basis.** A human reader scored **38 of the 60** rows in the blind CSV (`data/human_calibration_scores.csv`) without seeing judge scores; the scores were imported with `--import-csv`. The other 22 rows still carry the LLM first-pass anchor and are **excluded from the gate**: `analyze_sheet` computes agreement on `anchor.reader_verified_rows` only (`gate_basis: reader_verified_rows`, `n_basis: 38`), and a human basis meeting the ≥30 minimum makes the run human-validated for snapshot purposes while the sheet itself stays labelled `llm_first_pass`. Final instrument: `qwen3.8-flash` + `11.2-v9` + `11.2-cite-v2`. **Overall κ 0.679 (PASS on the κ branch), Spearman 0.593 (below the 0.7 branch), MAE 0.158, exact agreement 84%.** Per-dimension κ: support 0.542, specificity 0.653, usefulness 0.403, citation −0.036 (MAE 0.17, 86% exact — the reader cannot verify label reachability from a 12k excerpt, so this dimension measures a different construct and was not tuned). The pass is **thin and ceiling-heavy**: 30 of 38 reader overalls are 5, and six ±1 disagreements remain (`m02`, `m03`, `m06`, `q06`, `n17`, `t02` — the judge is lenient on four, one point strict on two). One anchor correction was made with reader confirmation: `retrieval-n17` 5/5/5 → 3/3/5/3, because the answer claims the context lacks feature ranges while its own excerpt contains "Very local (1–3 residues)". The 22 unread rows are the natural holdout for a stronger claim. Judge evolution: κ 0.026 (v8/gemini) → 0.387 (v8/Qwen) → 0.501 (v9/Qwen) → 0.679 after the n17 correction. `--rejudge` now invalidates rows when the judge model changes as well as the prompt version. The app_settings snapshot is suppressed whenever the gate basis is not human; a reader-verified basis ≥30 is allowed to snapshot.

### 3.10 Answerability metrics (`core/sage_answerability.py`, 11.3)

Runs over the same 60-answer sheet (no new Sage chats): citation precision/recall, link validity, and refusal correctness, plus the checks carried over from the 11.2 calibration record.

| Metric | Definition | Gate |
|---|---|---|
| citation precision | share of **cited** factual claims whose cited evidence supports them (partial counts against) | ≥0.9 |
| citation recall | share of extracted factual claims carrying a citation (with per-fact inheritance inside a reply) | reported |
| refusal accuracy | verified-absent questions answered with a refusal rather than an invention | ≥0.8 |
| label validity | bracketed labels resolving to the context, minus placeholders (`[Link]`, `[Theme · Month …]`) and malformed URLs | reported |
| corpus-scope claim | "archive/date range runs A to B" that misses >31 days of the context's actual span | reported |
| theme reachability | a claim's evidence sits under the theme its label names | reported (heuristic) |
| first-appearance risk | "X first appeared <date>" when X appears earlier in the context | reported |

Claims are extracted with the 10.3 prompts; each `[Theme · Month/Run …]` or `[Theme · Source · Date]` label resolves to its exact context block or article entry before a support verdict. The audit is a **pre-verdict** — `scratch/answerability_11_3_audit.md` lists every unsupported/partial claim for a human spot check. Infra failures exclude a row, never zero it.

**Recorded run (2026-12-17):** citation precision **0.908** (262 claims; gate passes narrowly), recall **1.000**, refusal accuracy **10/10 = 1.000**, label validity 0.996. The audit judge for this run was `gemini-3.5-flash-lite`; the module now pins **`deepseek-v4.1-flash`** (the Gemini free-tier quota was exhausted on 2026-12-17, and DeepSeek tracked the calibrated Qwen judge on the 11.2 prompt at lower latency). The precision split matters: **rollup labels 0.973, article labels 0.868** — article-level citations (specific source + date) are below the 0.9 bar on their own; e.g. `retrieval-q10` cites the 2026-10-01 NVIDIA AI Blog entry for Earth-2/Topping claims, but that entry is about GPT-6 Astra. Deterministic flags: 1 placeholder (`n07`), 1 corpus-scope mismatch (`n01`, fabricated 2026-11-27→12-15 window), 1 first-appearance risk (`t02`, earlier 2026-10-07 mention), 80 theme-reachability flags (heuristic; e.g. Lockdown Mode cited under Governance). 12 offline tests. Snapshot key: `sage_answerability_latest`.

### 3.11 Story-cluster pair eval (`core/story_eval.py`, 12.1)

The Phase 12.1 step gate: **cluster precision AND recall ≥0.85 on 100
hand-labelled article pairs**. `--generate` samples a stratified sheet from
the live archive (seed 121, 30-day window): same-story 30 (predicted
positive) / borderline cross-story 30 (cosine 0.70–0.85 within 3 days) /
same-source negatives 20 / random negatives 20; identical-title pairs
(re-ingested copies) are skipped so they cannot inflate precision. The
reader labels a **blind CSV** (`--export-csv`: no stratum, predicted label,
or cosine visible) — "do these two articles report the same news event?".
`--analyze` computes precision (wrong merges) and recall (missed merges) on
labelled pairs only — unlabelled rows are excluded, never zeros — and
snapshots `story_eval_latest`. `--stats` prints the cluster-count sanity
report (size distribution, top corroborated stories) that accompanies the
gate's manual-count check. The sheet is git-tracked
(`eval_sets/story_pairs_12_1.json`) and renders on Eval Sets.

---

## 4. Evaluation gates

### 4.1 Gate inventory

| Evaluation gate | Phase | Command | Comparison | Pass rule | Snapshot |
|---|---|---|---|---|---|
| **Retrieval hit-rate gate** | 3 | `python -m core.retrieval_eval` | dense retrieval vs labelled set | Recall@10 recorded as the baseline (0.833 → 0.917 on the curated set) | `retrieval_eval_latest` |
| **Capacity gate** | 4.4 | `python eval_capacity_gate.py` | legacy cap-12 vs cap-50 vs longer snippets | coverage gain measured on the same pool; the absolute ≥70% target stayed open for 4.5 | `scratch/eval_4_4_results.json` |
| **Map-reduce coverage gate** | 4.5 | `python eval_capacity_gate.py` (arm D) | chunked overflow vs cap-50 | coverage ≥70% | `scratch/eval_4_4_results.json` |
| **Ranking gate** | 4.6 | `python eval_ranking_gate.py` | all 4.6 signals off vs on | better source diversity / age / duplicate suppression at similar overlap | `scratch/eval_4_6_results.json` |
| **Phase 5 hybrid gate** | 5 | `python -m core.retrieval_eval --gate` | dense vs hybrid, same day | hybrid Recall@10 ≥ dense − ε; p95 ≤ 3s | `retrieval_eval_latest` |
| **Evaluation gate 6.2** | 6.2 | `python -m core.sage_eval --eval-gate` (legacy `--gate`) | legacy vs tier3 assembly | faithfulness no-regression (ε 0.02); chars/covered-month reduced ≥30%; coverage ≥0.75; ≥6 scored/arm | `sage_eval_latest` |
| **Evaluation gate 7** | 7 | `python -m core.sage_eval --eval-gate7` (legacy `--gate7`) | fast vs deep pipeline | deep faithfulness ≥ fast − 0.02; coverage ≥0.75; mean latency ≤60s; ≥6 scored/arm | `sage_eval_latest` |
| **Evaluation gate 8** | 8 | `python -m core.sage_eval --eval-gate8` (legacy `--gate8`) | current code vs live rolling baseline **and** previous gate8 snapshot | no regression, ε 0.02; ≥10 baseline judgments required | `sage_eval_latest` (arm `gate8`) |
| **Extraction gate** | 10.1 | `python eval_content_extraction.py` | 200-article stratified sample | success ≥80%; failure ≤10%; median chars ≥1,500; p95 fetch ≤3s; zero robots violations | printed/JSON report |
| **Chunk-quality gate** | 10.2 | chunk stats + backlog queries | chunk corpus vs design limits | no empty/over-cap chunks; storage projection ≤300MB/12mo; embedding backlog 0; idempotent re-embed | Supabase tables + phase notes |
| **Citation-support gate** | 10.3 | `python eval_citation_support.py` | claims vs the exact evidence seen | human-checked support ≥0.9 | `citation_support_latest` |
| **Passage retrieval gate** | 10.4 | `python -m core.retrieval_eval_10_4 --gate` | baseline ± regression guards; hybrid vs passage-scan | recorded baseline defended at ±0.02; aspirational Recall@10 ≥0.85, nDCG@10 ≥0.65 | `retrieval_eval_10_4_latest` |
| **Paired A/B harness validation** | 11.1 | `python -m core.eval_ab --preset selfcheck` | same config A/A + injected 5% degradation (simulated on recorded scores) | A/A false-positive rate <10% (200 trials); degradation detected in ≥80% of 20 trials | `eval_ab_selfcheck_latest` |
| **Human calibration gate** | 11.2 | `python -m core.sage_calibration --analyze` | pinned judge vs reader, 4-dimension 1–5 rubric; gate computed on `reader_verified_rows` when the sheet is mixed | ≥30 paired human answers; quadratic-weighted κ ≥0.6 OR Spearman ≥0.7. **PASSED 2026-12-17:** n=38, κ 0.679, ρ 0.593 | `sage_calibration_latest` |
| **Answerability gate** | 11.3 | `python -m core.sage_answerability --gate` | extracted claims vs cited evidence; refusals on verified-absent questions | citation precision ≥0.9; refusal accuracy ≥0.8. **PASSED 2026-12-17 (pre-verdict):** precision 0.908, refusal 1.000 | `sage_answerability_latest` |
| **FTS sparse-leg A/B** | 11.1 (applied) | `python -m core.eval_ab --preset fts --metric article_ndcg --overrides-b '{"retrieval_fts_min_coverage":2}'` | FTS `and` vs `cascade` + coverage sort on the 10.4 set | paired bootstrap 95% CI; recorded verdict (not a permanent gate) | `eval_ab_latest` |
| **Evaluation gate 9** | 11.4 | `python -m core.sage_eval --eval-gate9` (legacy `--gate9`) | paired A/B (`core.eval_ab` preset sage), 3 seeds, bootstrap 95% CI; decision block / ship / do_not_ship_on_null / insufficient_data | block on a CI entirely below zero; ship only on a CI entirely above zero; a null result is not evidence; page 7 renders the CI band and per-question deltas | `sage_eval_gate9_latest` |
| **Cluster gate** | 12.1 | `python -m core.story_eval --analyze` | story assignment vs 100 hand-labelled article pairs (blind CSV) | ≥100 labelled pairs; precision AND recall ≥0.85; cluster count sanity-checked against a manual count (`--stats`). **Implementation landed 2026-12-18; the sanity check caught a runaway newsletter chain (1,123 articles) → migration-26 event-lifecycle guards + `--repair` fix loop; gate pending reader labels** | `story_eval_latest` |

### 4.2 Recorded outcomes (for orientation, not a substitute for the docs)

| Gate | Recorded verdict |
|---|---|
| Phase 3 retrieval | Recall@10 **0.833** (2026-11-10 seed set) → **0.917** (2026-11-27 curated 24-question set) |
| Phase 4.4 capacity | narrative-only coverage **38.4% → 54.9%**; processed fraction 22% → 81% |
| Phase 4.5 map-reduce | coverage **74.1%** (≥70% cleared); processed 251/274 (92%) |
| Phase 4.6 ranking | distinct sources 19 → 24; mean age 7.27 → 6.34 days; 0 duplicate pairs fed |
| Phase 5 hybrid | dense **0.875** = hybrid **0.875**; p95 **1918ms** ≤ 3000ms |
| Evaluation gate 6.2 | faithfulness **0.925 → 0.975**; chars/covered-month **−80%**; coverage 0.90 |
| Evaluation gate 7 | deep **0.950** vs fast **0.900**; coverage 0.90; mean latency 44.1s |
| Evaluation gate 8 | standing gate; last recorded macro mean **0.925–1.000** across Phases 8–10 |
| Citation support | run 5 **48/50 = 96.0%** human-checked; run 6 (post-10.4 fixes) **47/50 = 94.0%** |
| Passage retrieval | hybrid article Recall **0.662** / attached-passage **0.370**; passage-scan Recall **0.657** / nDCG **0.547**; baseline guarded at ±0.02 |
| 11.1 harness self-check | **PASSED** (2026-12-14): A/A false positives **7/200 = 3.5%** (<10%); 5% degradation detected **20/20 = 100%** (≥80%) |
| 11.1 FTS sparse-leg A/B | `and` → `cascade`+coverage: hybrid provenance **4/88 → 88/88** questions, sparse hits **0.45 → 10.0** per top-10; article Recall **0.662 → 0.698** (Δ +0.036, CI −0.030…+0.105), article nDCG **0.566 → 0.598** (Δ +0.032, CI −0.017…+0.081), attached-passage Recall **0.370 → 0.378** (Δ +0.008, CI −0.055…+0.078). Verdict: **no detectable difference** → default stays `and`; candidate available behind `retrieval_fts_query_mode` |
| 11.2 human calibration | **Sample generated 2026-12-15** on Qwen 3.8 Flash: 60/60 answers across the planned strata; `citation_validity` deterministic. **Human reader scored 38/60 rows (2026-12-17); gate PASSED on the reader basis:** `qwen3.8-flash` + `11.2-v9` overall **κ 0.679** (κ branch) / ρ 0.593 (below 0.7), MAE 0.158, exact 84%; per-dimension κ support 0.542, specificity 0.653, usefulness 0.403, citation −0.036 (deterministic; not tuned). Basis `reader_verified_rows` (22 LLM-anchored rows excluded); one confirmed anchor correction (`n17` false absence). Thin, ceiling-heavy pass with six ±1 residuals; the 22 unread rows are the holdout. History: v5 LLM anchor κ 0.522 / ρ 0.711; v6 κ 0.671 / ρ 0.592; v8/gemini κ 0.026; v8/Qwen κ 0.387 |
| 11.3 answerability | **PASSED 2026-12-17 (pre-verdict):** citation precision **0.908** (262 claims; gate ≥0.9), recall 1.000, refusal accuracy **1.000** (10/10), label validity 0.996. Split: rollup labels 0.973 / article labels 0.868 — article-level citations are below the bar alone (`q10` cites the wrong NVIDIA entry). Deterministic flags: 1 placeholder (`n07`), 1 scope mismatch (`n01`), 1 first-appearance risk (`t02`), 80 theme-reachability flags (heuristic). 12 offline tests. Human spot check of the audit sheet remains |
| 11.4 gate integration | **DONE 2026-12-17:** `python -m core.sage_eval --eval-gate9` wraps the paired A/B harness and maps the CI to block / ship / do_not_ship_on_null / insufficient_data; snapshot `sage_eval_gate9_latest` (separate from gate 8's `sage_eval_latest`). Page 7 **🚦 Shipping Gates** renders the CI band, per-question deltas, and judge/answerability calibration status. Shipping rule in `SAGE.md` §5.4. Gate 8 retained for history |

### 4.3 Gate mechanics (shared rules)

1. **Same-day controls.** A comparison is valid only against the same archive on the same day. Stale snapshots are context, not controls. The Phase 5 methodology — stash → gate → restore → gate — distinguishes a real change from run variance.
2. **Guard, don't chase.** Once a baseline is recorded, the gate defends it within epsilon (currently 0.02). Aspirational targets remain visible but do not block on noise.
3. **Eval isolation.** Evaluation rows never enter the rolling baseline that production guardrails read.
4. **Snapshots are durable.** Verdicts persist to `app_settings` and render on Eval Sets; they survive local restarts and redeploys.
5. **The judge is an instrument.** Changing the judge model or prompt is a product change: version it with the eval snapshot. The same-prompt variance observed in Phase 9 (0.887–1.000 against ε = 0.02) is why Phase 11 exists.
6. **Pair, then infer.** Paired runs average replicates within `(question, arm)`, difference per question, and bootstrap over questions — the question is the unit of generalisation. A failure is an excluded row, never a zero. `no_detectable_difference` is not a licence to ship a default flip.
7. **Validate the instrument before trusting it.** The 11.1 self-check runs the same `analyze()` path as live changes: A/A must be quiet, an injected 5% degradation must be loud.
8. **Document with the code.** Each closed gate updates this page, the focused doc, and the phase notes in [ROADMAP_HISTORY.md](ROADMAP_HISTORY.md).

---

## 5. Guardrails (runtime)

These protect quality automatically; they are not gates and do not require a human verdict.

### 5.1 Sage grounding guard (`core/sage_guard.py`)

| Signal | Action | Revert |
|---|---|---|
| Rolling faithfulness mean (last 20) **< 0.80** with ≥10 judgments | `sage_strict_grounding`: cite-or-drop mandate + temperature cap 0.2 in both Sage modes | rolling mean **≥ 0.85** (hysteresis) clears the flag automatically |

- **Disabled by default**, armed by the 🛡️ toggle on Quality Evaluation.
- Every action is audited to `app_settings.sage_grounding_state` (history capped at 20) and surfaced as a status card on page 7.
- Scout/revision keep their own 0.3 temperature; only answer/draft calls are capped.

### 5.2 Auto-remediation (`core/auto_remediation.py`)

Opt-in, bounded, reversible (`auto_remediation_enabled`):

| Trigger | Action | Bound |
|---|---|---|
| Faithfulness < threshold | strict anti-hallucination mode on; temperature → 0.1 | never raises temperature back |
| Coverage < threshold | `max_tokens` += 500 | hard cap 2500 |
| Per-theme classifier < threshold | apply evaluation keyword suggestions | ≤5 terms/theme/round; weight ≤2 (weight-3 stays human-approved); one experiment per theme |

Rollback: if a theme's score drops below the pre-experiment baseline, the auto-applied terms are removed and that theme is skipped for the round (no oscillation). State lives in `data/auto_remediation_state.json`; every action is recorded in `raw_metrics.auto_remediation`.

### 5.3 Judge-failure semantics

- LLM judge errors, unparseable responses, unmatched pairs, and failed pairs are **counted and excluded**, never scored as zeros.
- A judge that scores nothing is marked `skipped`; charts render a gap, not a fabricated 1.0.
- A judge outage must never masquerade as mass hallucination or perfect uniqueness.

### 5.4 Budget, latency, and degradation guardrails

| Guardrail | Limit / behaviour |
|---|---|
| Retrieval latency | p95 ≤ 3s (Phase 5 and 10.3 gates) |
| Context budget | passage evidence growth ≤10% vs the prior baseline (10.3) |
| Storage | 12-month projections checked at each evidence-layer gate (10.2 ≈270–300MB) |
| Gateway | per-request timeouts + hard wall-clock deadline bounding each fallback chain; health tracking |
| Summariser | gateway → non-LLM extractive fallback; fallback ledger marks only actually-surfaced articles |
| Extraction | trafilatura → readability → RSS summary; `content_status` records `full` / `summary_only` / `failed` |
| Embeddings | resumable backfill; quota-aware context-fit bypass; missing vectors degrade to the previous path |
| Deep research | any stage failure degrades (`sage_deep_research_enabled`); the Analyst surfaces a notice rather than a silent bad answer |
| Cost posture | free-tier guardrails documented in ROADMAP_V2 §2.3; every phase does a budget check |

### 5.5 Kill switches

| Flag | Default | Reverts to |
|---|---|---|
| `hybrid_retrieval_enabled` | True | dense-only retrieval |
| `passage_retrieval_enabled` | True | article-level evidence (no passage attachment) |
| `sage_tier3_enabled` | True | pre-6.2 article-window assembly |
| `sage_deep_research_enabled` | True | fast-path delegation |
| `sage_exemplars_enabled` | True | no few-shot exemplar block |
| `sage_history_budget_enabled` | True | legacy unbounded verbatim conversation fold |
| `sage_condense_enabled` | True | raw follow-up question to retrieval |
| `sage_followups_enabled` | True | no suggested drill-down chips |
| `sage_guard_enabled` | False | grounding guard inactive |
| `auto_remediation_enabled` | False | no automatic remediation |
| `content_extraction_enabled` | True | RSS-summary-only evidence |
| `chunking_enabled` / `chunk_embedding_enabled` | True | article-level vectors only |
| `monthly_synthesis_enabled` | True | no Tier-3 rollup job |
| `retrieval_fts_query_mode` | `and` | `or` / `cascade` are gated candidates; the setting is the switch |
| `classification_mode` = `deterministic` | `hybrid` | skip classifier gate 3 (LLM) |
| `story_clustering_enabled` | True | no story assignment or recluster (existing stories stay readable) |
| `story_recluster_enabled` | True | incremental assignment only; no HDBSCAN merge pass |

---

## 6. Planned instruments (Phases 11–15)

| Phase | Instrument | Gate |
|---|---|---|
| ~~**11.1**~~ **done 2026-12-14** | Paired A/B harness (`core/eval_ab.py`): config A vs B, 3 seeds, per-question pairing, bootstrap 95% CI, win rate | **PASSED**: A/A FPR 3.5% (<10%); 5% injection caught 20/20 (≥80%) |
| ~~**11.2**~~ **done 2026-12-17** | Human calibration: 60-answer sheet, human reader scored 38/60 blind rows, pinned rubric judge (`qwen3.8-flash`, `11.2-v9`, `11.2-cite-v2`), git-tracked sheet workflow (`--score` / CSV / `--fill-failures` / `--rejudge`), gate computed on `reader_verified_rows` | **PASSED** on the reader basis: κ **0.679** (≥0.6), ρ 0.593 (below 0.7), MAE 0.158, exact 84%. Thin/ceiling-heavy; 22 unread rows remain as holdout |
| ~~**11.3**~~ **done 2026-12-17 (pre-verdict)** | Answerability metrics (`core/sage_answerability.py`): citation precision/recall on extracted claims, link validity, refusal correctness on verified-absent questions | **PASSED narrowly**: citation precision **0.908** (≥0.9; rollup 0.973 / article 0.868), refusal accuracy **1.000** (≥0.8); human spot check of the audit sheet recommended |
| ~~**11.4**~~ **done 2026-12-17** | Evaluation gate 9 (`core.sage_eval --eval-gate9` / `--gate9`) wraps the paired A/B harness and turns its CI into a shipping decision; page 7 shows the CI band, per-question deltas, and calibration status; shipping rule in [SAGE.md](SAGE.md) §5.4 | **DONE**: gate 8 retained for historical comparison; every Phase 12–14 change uses gate 9 |
| **12.1** *(implementation landed 2026-12-18)* | Story clustering (`core/story_clusterer.py`, migration 25, Stories page, `core/story_eval.py`) | cluster precision/recall ≥0.85 on 100 hand-labelled pairs — **gate pending reader labels** |
| **12.2** | Story-aware briefs | repetition reduction ≥30%; no Coverage/faithfulness regression |
| **12.3** | Change feed | change-feed precision ≥0.8 on 50 human-checked items |
| **12.4** | Cluster/change-feed eval sets + explainability | same as 12.1/12.3, repeatable |
| **13.1** | Entity/claim extraction | entity F1 ≥0.85 on 100 articles; alias-merge precision ≥0.9 |
| **13.2** | Read-only query tools | tool-selection ≥0.9 on 50 questions; answer accuracy ≥0.85; zero write access; p95 <2s |
| **13.3** | Sage router (retrieval / tool / both) | paired gate: no retrieval regression; tool questions +20pp |
| **13.4** | Entity timeline UI | smoke + reader usefulness ≥4/5 on 10 entities |
| **14.1** | Scheduled pipeline + health/SLO page | 14 consecutive clean runs; freshness <24h; app start <2s |
| **14.2** | Digest and alerts | delivery ≥99%; ≥1 new story/day; link-open ≥5 of 7 days |
| **14.3** | Personalization | A/B preference ≥70%; theme entropy within 10% of Full pulse |
| **14.4** | Diversity and counterpoints | counterpoint coverage ≥50% on top-10; no faithfulness regression |
| **15.1** | Auth/RLS security checklist | anon cannot write; cross-user reads denied; keys absent from logs/client |
| **15.2** | CI | green on `main` for two weeks; a deliberately broken test fails the PR |
| **15.3** | Observability/SLOs/cost | simulated failure triggers alert; cost/day within budget |
| **15.4** | Maintainability | three largest modules split; restore drill succeeds; doc check passes |

**Phase 12 may now start:** evaluation gate 9 replaced absolute gate 8 for answer/assembly changes on 2026-12-17; gate 8 stays available for historical comparison only.

---

## 7. Where results live

| Surface | What it shows |
|---|---|
| **Page 7 — Quality Evaluation** | Run judge history, rolling Sage faithfulness, classifier-gate stats, grounding-guard status, remediation controls |
| **Page 9 — Eval Sets** | Every git-tracked question set, latest snapshot score, gate verdict, runner command |
| **Page 12 — Product Roadmap** | Product-language status of both programs |
| `app_settings.sage_eval_latest` | Latest macro-eval / gate 7 / gate 8 verdict and per-question rows |
| `app_settings.retrieval_eval_latest` | Latest hit-rate eval / Phase 5 gate |
| `app_settings.retrieval_eval_10_4_latest` | Latest 88-question passage eval |
| `app_settings.citation_support_latest` | Latest citation-support verdict |
| `app_settings.eval_ab_latest` | Latest paired A/B run: arms, settings, per-question deltas, CI, win rate, sparse-leg diagnostics |
| `app_settings.eval_ab_selfcheck_latest` | Latest A/A + injected-degradation validation of the harness |
| `app_settings.sage_calibration_latest` | Judge-vs-human κ/Spearman, per-dimension agreement, and calibration gate verdict |
| `app_settings.sage_grounding_state` | Grounding-guard action audit (capped history) |
| `app_settings.story_eval_latest` | Latest 12.1 cluster-gate verdict: precision/recall, confusion counts, per-stratum breakdown, labelled basis |
| `app_settings.story_recluster_state` | Nightly recluster due-check stamp + last result |
| `quality_evaluations` / `sage_evaluations` | Per-run and per-reply judge rows |
| `llm_calls` | Cost, latency, model, and provenance for every LLM call (including eval runs) |

---

## 8. Runbook (cheat sheet)

```bash
# --- Evaluation gates ---
python -m core.sage_eval --eval-gate        # evaluation gate 6.2 (legacy: --gate)
python -m core.sage_eval --eval-gate7       # evaluation gate 7 (legacy: --gate7)
python -m core.sage_eval --eval-gate8       # evaluation gate 8, standing regression (legacy: --gate8)
python -m core.retrieval_eval --gate        # Phase 5 hybrid retrieval gate
python -m core.retrieval_eval_10_4 --gate   # Phase 10.4 passage retrieval gate
python eval_citation_support.py             # Phase 10.3 citation-support gate
python -m core.eval_ab --preset selfcheck   # Phase 11.1 harness validation (A/A + power)

# --- Human calibration (Phase 11.2) ---
python -m core.sage_calibration --generate    # 60 answers + pinned judge scores
python -m core.sage_calibration --export-csv  # score in a spreadsheet, then --import-csv
python -m core.sage_calibration --analyze     # kappa / Spearman + gate

# --- Paired A/B comparisons (Phase 11.1) ---
python -m core.eval_ab --preset fts --metric article_ndcg --overrides-b '{"retrieval_fts_min_coverage":2}'
python -m core.eval_ab --preset fts --metric passage_recall
python -m core.eval_ab --preset sage --arm-a tier3 --arm-b tier3 --seeds 3

# --- Story clustering (Phase 12.1) ---
python backfill_stories.py                    # drain the assignment backlog (+ recluster)
python -m core.story_eval --generate          # 100-pair stratified sheet
python -m core.story_eval --export-csv        # blind labelling CSV
python -m core.story_eval --import-csv        # import reader labels
python -m core.story_eval --analyze           # precision/recall + cluster gate
python -m core.story_eval --stats             # cluster-count sanity report

# --- Evaluations without a pass/fail gate ---
python -m core.sage_eval --arm tier3        # one macro-eval arm
python -m core.retrieval_eval_10_4          # both retrieval arms
python eval_content_extraction.py           # extraction yield
python eval_capacity_gate.py                # coverage under different caps
python eval_ranking_gate.py                 # deterministic ranking comparison
```

**Shipping rule:** any change to Sage context assembly, prompts, or answer-affecting settings runs evaluation gate 9 (`--eval-gate9`; gate 8 remains for historical comparison) before shipping. A significant regression blocks; a significant improvement permits; a null result is not evidence and must not flip a default. Retrieval changes additionally run the relevant retrieval gate. See [SAGE.md](SAGE.md) §5.4.

---

## 9. Open instrument gaps

These are known limits, recorded so no one mistakes a green gate for proven truth:

1. **Variance exceeded epsilon.** Phase 9 same-prompt scores ranged 0.887–1.000 against ε = 0.02. The 11.1 paired harness quantifies that noise; evaluation gate 9 (`--eval-gate9`) is now the shipping gate, and a null paired result is explicitly not treated as improvement. Gate 8 remains for historical comparison.
2. **The 11.2 pass is thin and partly ceiling-driven.** A human reader scored 38/60 rows; the gate passes on κ 0.679 (§3.9), but 30 of the 38 overalls are 5, the ρ branch (0.593) does not pass, and six ±1 disagreements remain. The 22 unread rows are the natural holdout: scoring them (and re-scoring ~10 existing rows blind) would test whether the 0.679 holds outside the rows the prompt was tuned against. Until then, treat the pass as calibration **on the reader-verified basis**, not a claim that the judge matches human judgement everywhere.
3. **Faithfulness-to-context is not truth.** A reply can be faithful to an LLM-written rollup. Citation support (10.3) and answerability metrics (11.3) narrow this gap.
4. **The FTS sparse leg was inert; re-enabling it is not yet proven better.** `websearch_to_tsquery` ANDs every content word, so the runtime "hybrid" was effectively dense-only (10.4 headline). Phase 11.1 implemented `or` / `cascade` query construction behind `retrieval_fts_query_mode`, plus a coverage-sorted OR filter. The sparse leg now fires on **88/88** questions, but the paired gate found **no detectable difference** in article recall/nDCG or attached-passage recall (point estimates positive, CIs including zero). The default therefore stays `and`; a better sparse ranker (content-text FTS, IDF-aware ranking) or RRF re-tuning is the next candidate.
5. **Passage attachment is best-match, not answer-match.** The runtime attaches one best passage per article (10.3); the 10.4 eval showed it often is not the answer passage. Improving attachment is a later retrieval step.
6. **Unanswerable questions are measured, not yet gated.** The 10.4 set reports refusal diagnostics; Phase 11.3 turns refusal correctness into a gate.
7. **Mixed sheets need a basis, and the gate can pass on one branch.** Since 2026-12-17, `analyze_sheet` computes agreement on `anchor.reader_verified_rows` when the sheet is LLM-anchored but has a human-verified subset; the result records `gate_basis`/`n_basis` and a basis of ≥30 reader rows enables the snapshot. An LLM-anchored sheet with no reader subset is still suppressed. The OR-gate (κ or ρ) means one branch can carry the verdict: the final pass is κ 0.679 with ρ 0.593, while the 2026-12-15 LLM anchor hit ρ 0.711 with κ 0.522. Whether the shipping rule should require **both** branches is still an open closeout decision.
8. **Citation precision is carried by rollup citations; article-level citations are weaker.** The 11.3 run passes overall at 0.908, but the split is **rollup 0.973 / article 0.868**: a specific `[Theme · Source · Date]` label is wrong often enough to fail the 0.9 bar alone (e.g. `q10` cites the 2026-10-01 NVIDIA AI Blog entry for Earth-2 claims, but that entry is about GPT-6 Astra). The overall number is also a **pre-verdict** from a small judge; the audit sheet needs a human spot check. Tightening citation-to-source selection — prefer the article entry whose passage actually supports the claim, not a same-source neighbour date — is the next 11.3 follow-up. Theme reachability remains a heuristic count, not a gate.

---

*When a new evaluation, gate, guardrail, or kill switch lands: update this page in the same change, then the focused doc and [ROADMAP_HISTORY.md](ROADMAP_HISTORY.md).*