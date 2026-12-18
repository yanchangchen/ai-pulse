"""Product-facing roadmap view for AI Pulse.

The technical plans of record are ``Future.md`` (Sage RAG, Phases 0–9) and
``docs/ROADMAP_V2.md`` (evidence → delivery, Phases 10–15).  This module is
the single aggregated, *product-language* view rendered by
``pages/12_Product_Roadmap.py``: what each phase lets a reader do, not how
it is implemented.

Keep statuses here current when a phase or sub-step closes — this file is
the product dashboard, while the two source roadmaps remain the engineering
contract.  ``tests/test_product_roadmap.py`` pins the structure.
"""

STATUS_SHIPPED = "shipped"
STATUS_IN_PROGRESS = "in_progress"
STATUS_PLANNED = "planned"

# (icon, label) shown in the UI; order is also the rendering order.
STATUS_LABELS = {
    STATUS_SHIPPED: ("✅", "Shipped"),
    STATUS_IN_PROGRESS: ("🚧", "In progress"),
    STATUS_PLANNED: ("🗓️", "Planned"),
}

LAST_UPDATED = "2026-12-18"

# Evidence-layer facts shown as proof on the roadmap page (Phase 10.2).
ARCHIVE = {"passages": 26_465, "articles": 4_909, "avg_tokens": 712}

PRODUCT = {
    "name": "AI Pulse",
    "one_liner": (
        "A daily AI intelligence analyst that reads 30+ engineering blogs and "
        "newsletters, remembers what it read, and answers questions with "
        "evidence you can click."
    ),
    "audience": (
        "AI engineers, product leaders and analysts who need to know what "
        "changed in AI, why it matters, and what to do about it."
    ),
    "promise": (
        "Every answer can be traced to the article that supports it, every "
        "quality claim is measured before it ships, and the day's signal "
        "reaches you without having to remember to open a dashboard."
    ),
}

# The product at a glance — deliberately non-technical.
FLOW_DIAGRAM = """\
        30+ AI engineering blogs & newsletters
                      │  every day
                      ▼
  ┌──────────────┐   ┌──────────────┐   ┌──────────────┐
  │    CURATE    │ → │   REMEMBER   │ → │     ASK      │
  │ sort into 8  │   │ articles →   │   │ Sage answers │
  │ themes and   │   │ daily briefs │   │ with cited   │
  │ write briefs │   │ → month arcs │   │ evidence     │
  └──────────────┘   └──────────────┘   └──────┬───────┘
                                               │
                                  every answer is graded,
                                  and the grade feeds back"""

# Two programs, one product story.  Phases 0–9 built the analyst; phases
# 10–15 make its inputs, its measurements and its delivery decision-grade.
PROGRAMS = [
    {
        "chapter": "Chapter 1",
        "title": "A trustworthy AI analyst",
        "timeframe": "Phases 0–9 · complete",
        "blurb": (
            "Build the analyst first: reliable models, grounded answers, "
            "three levels of memory, a research team that checks its work, "
            "and a conversation that holds together."
        ),
        "phases": [
            {
                "number": "0",
                "title": "Foundations",
                "status": STATUS_SHIPPED,
                "headline": "One reliable engine, with receipts.",
                "user_value": (
                    "Sage runs through one routing layer with automatic "
                    "fallbacks, and every model call is logged and traced — "
                    "so when an answer looks wrong, you can see exactly which "
                    "model, source and step produced it."
                ),
                "proof": "A live trace and a matching call record verified end to end.",
            },
            {
                "number": "1",
                "title": "Conversation foundations",
                "status": STATUS_SHIPPED,
                "headline": "Ask naturally, keep what you found.",
                "user_value": (
                    "Choose a period or theme next to the question, save a "
                    "thread, and export it — your research survives a refresh "
                    "and follows you across devices."
                ),
                "proof": "Saved threads restored after restarts; exports carried their scope.",
            },
            {
                "number": "2",
                "title": "Grounded answers and citations",
                "status": STATUS_SHIPPED,
                "headline": "Every reply points at a real article.",
                "user_value": (
                    "Answers open with the direct answer, then show the "
                    "evidence with clickable source links. A second AI reads "
                    "every reply against the evidence and grades how well it "
                    "is supported."
                ),
                "proof": "Faithfulness grading runs on every reply; citation links are checked against stored articles.",
            },
            {
                "number": "3",
                "title": "Meaning-based search",
                "status": STATUS_SHIPPED,
                "headline": "Find the idea, not just the exact words.",
                "user_value": (
                    "Each article gets a 'meaning fingerprint', so a question "
                    "about “reasoning cost” can find an article that "
                    "says “thinking budget” — even with no shared "
                    "keywords."
                ),
                "proof": "Retrieval quality measured on a curated question set and watched for two weeks.",
            },
            {
                "number": "4",
                "title": "Nothing falls through the cracks",
                "status": STATUS_SHIPPED,
                "headline": "Every story in the pool gets processed.",
                "user_value": (
                    "Busy themes no longer quietly drop articles: the backlog "
                    "drains fairly, large themes are summarised in batches "
                    "then merged, and every brief states exactly how many "
                    "articles it reflects."
                ),
                "proof": "Coverage experiments on the same article pool; every missed and aged-out article is recorded.",
            },
            {
                "number": "5",
                "title": "Search two ways",
                "status": STATUS_SHIPPED,
                "headline": "Exact words and meaning, fused into one ranking.",
                "user_value": (
                    "Keyword search catches names and numbers; meaning search "
                    "catches concepts phrased differently. Both are combined, "
                    "and dates in your question bound the search window."
                ),
                "proof": "Old-vs-new retrieval compared on the same day and question set; latency stayed inside budget.",
            },
            {
                "number": "6",
                "title": "Three levels of memory",
                "status": STATUS_SHIPPED,
                "headline": "Ask about a Tuesday or a whole quarter.",
                "user_value": (
                    "The archive remembers at three zoom levels — individual "
                    "articles, daily theme briefs, and monthly arcs. A "
                    "multi-month question gets the right altitude for each "
                    "part instead of flooding the model with everything."
                ),
                "proof": "Side-by-side assembly test: same or better grounding at one-fifth the reading cost per month.",
            },
            {
                "number": "7",
                "title": "A research team in a box",
                "status": STATUS_SHIPPED,
                "headline": "Plan, draft, fact-check — before you see it.",
                "user_value": (
                    "Opt-in deep research splits a hard question into focused "
                    "searches, writes a draft, then a separate reviewer "
                    "validates every statement against the evidence and drops "
                    "anything unsupported."
                ),
                "proof": "Same-day deep-vs-fast evaluation; the first run failed and the fixes were re-gated.",
            },
            {
                "number": "8",
                "title": "An analyst that learns from its grades",
                "status": STATUS_SHIPPED,
                "headline": "Good answers become examples; weak claims become warnings.",
                "user_value": (
                    "Highly rated replies become worked examples, your "
                    "thumbs-down corrections join the learning set, and a "
                    "guard automatically tightens grounding when the rolling "
                    "quality score dips — then relaxes when it recovers."
                ),
                "proof": "A standing quality check runs before changes to answers or evidence ship.",
            },
            {
                "number": "9",
                "title": "Conversations that hold",
                "status": STATUS_SHIPPED,
                "headline": "Follow-ups, long threads and saved scopes all behave.",
                "user_value": (
                    "Long conversations stay affordable and grounded; "
                    "“what about Gemini?” is resolved into a real "
                    "question before search; saved threads restore their exact "
                    "date range, and a failed turn can be retried in place."
                ),
                "proof": "Side-by-side runs, including a same-day control that proved a feared regression was noise.",
            },
        ],
    },
    {
        "chapter": "Chapter 2",
        "title": "Decision-grade intelligence",
        "timeframe": "Phases 10–15 · in progress",
        "blurb": (
            "Now the work moves from the analyst to its inputs, its "
            "measurements, and how the intelligence reaches you — so every "
            "answer is grounded in real article text and every quality claim "
            "is defensible."
        ),
        "phases": [
            {
                "number": "10",
                "title": "Evidence depth",
                "status": STATUS_SHIPPED,
                "headline": "Read the article, not the teaser.",
                "user_value": (
                    "Ask “what exactly did they say?” and get the "
                    "sentence that supports the answer — with a link you can "
                    "verify — instead of a summary of a summary."
                ),
                "proof": "Extraction yield, chunk-quality checks, and a passage-recall evaluation before trust.",
                "milestones": [
                    ("10.1", "Full-text archive", STATUS_SHIPPED,
                     "95.8% of the archive now carries usable article text — the full body where available, the article's own summary otherwise."),
                    ("10.2", "Passage library", STATUS_SHIPPED,
                     "26,465 passages from 4,909 articles, each searchable by meaning — so a question can land on the right paragraph."),
                    ("10.3", "Passage-level answers and citations", STATUS_SHIPPED,
                     "Sage cites the exact supporting passage — verbatim excerpts with stored offsets, no duplicates, behind a kill switch. Citation support: 96.0% on 50 human-checked claims."),
                    ("10.4", "Retrieval evaluation upgrade", STATUS_SHIPPED,
                     "88 questions with gold article + passage labels; Recall/nDCG/MRR at both levels, baseline recorded and guarded. Caught the inert FTS leg and fixed the milestone-drift bug."),
                ],
            },
            {
                "number": "11",
                "title": "Measurement you can trust",
                "status": STATUS_SHIPPED,
                "headline": "Confidence intervals, not lucky scores.",
                "user_value": (
                    "Shipping decisions become statistically defensible: "
                    "old and new versions are compared side by side, repeated, "
                    "and calibrated against human ratings. Citations are "
                    "checked for real support, and unanswerable questions are "
                    "counted."
                ),
                "proof": "Two identical runs stay flat, a deliberately weakened version is caught, and the AI judge agrees with human ratings.",
                "milestones": [
                    ("11.1", "Paired A/B harness", STATUS_SHIPPED,
                     "Config A vs B on the same questions, repeated and paired, with a bootstrap confidence interval. Its self-check passed: identical runs stayed flat (3.5% false positives) and a 5% injected decline was caught 20/20 times."),
                    ("11.2", "Human-calibrated judging", STATUS_SHIPPED,
                     "A human reader scored 38 of the 60 answers blind and the judge agreed strongly enough to pass the gate (quadratic-weighted kappa 0.679, against a 0.6 bar), after the judge was moved to Qwen 3.8 Flash and its rubric revised. 22 unread answers remain as a holdout for a stronger check."),
                    ("11.3", "Citation and answerability metrics", STATUS_SHIPPED,
                     "Every factual claim is checked against the source it cites, links are validated, and questions with no answer in the archive are checked for honest refusals. Citation precision measured 0.908 against a 0.9 bar and refusals were correct 10/10; specific article-level citations (0.868) remain weaker than theme rollups (0.973)."),
                    ("11.4", "One shipping rule", STATUS_SHIPPED,
                     "A candidate change now ships only when a paired run shows a genuine improvement; a regression blocks it, and no detectable difference is not treated as a win. The Quality Evaluation page shows the confidence band and per-question deltas next to the judge-calibration status."),
                ],
            },
            {
                "number": "12",
                "title": "News as stories",
                "status": STATUS_IN_PROGRESS,
                "headline": "See the event and how it evolved.",
                "user_value": (
                    "Related coverage is grouped into a story with a source "
                    "count and a timeline, so the daily view is not 40 "
                    "near-identical headlines. A “since last run” feed "
                    "says what is new, escalating, resolved or contradicted."
                ),
                "proof": "Cluster precision and recall on hand-labelled pairs; a human-checked change feed.",
                "milestones": [
                    ("12.1", "Story clusters", STATUS_IN_PROGRESS,
                     "Articles are grouped into stories on the Stories page — each with a source count, a timeline, and a per-article similarity showing why it belongs. Merges are reversible and wrong members can be detached. Implementation landed 2026-12-18; the gate awaits 100 hand-labelled article pairs."),
                    ("12.2", "Story-aware briefs", STATUS_PLANNED,
                     "Daily briefs group coverage by story and label how many sources report it, so repetition drops and corroboration is visible."),
                    ("12.3", "Since-last-run change feed", STATUS_PLANNED,
                     "A delta view says what is new, escalating, or resolved since the last run — what changed, not just what happened."),
                    ("12.4", "Auditable clustering", STATUS_PLANNED,
                     "Cluster and change-feed eval sets with recorded, repeatable verdicts; grouping explainability in the UI."),
                ],
            },
            {
                "number": "13",
                "title": "Exact answers",
                "status": STATUS_PLANNED,
                "headline": "Counts, lists and timelines — answered precisely.",
                "user_value": (
                    "Questions like “how many model releases in "
                    "September?” or “which companies shipped coding "
                    "agents this quarter?” are answered from a structured "
                    "index with read-only tools, not guessed from prose."
                ),
                "proof": "Tool-selection and answer accuracy on a curated question set; no tool can write.",
            },
            {
                "number": "14",
                "title": "Intelligence that comes to you",
                "status": STATUS_PLANNED,
                "headline": "A daily digest, not a dashboard you must remember.",
                "user_value": (
                    "Ingestion runs on a schedule. The day's signal arrives by "
                    "email or Slack, filtered to the companies and topics you "
                    "track, with a counterpoint view so you do not live in a "
                    "bubble."
                ),
                "proof": "Scheduled runs stay fresh and green; digest delivery and reader engagement are measured.",
            },
            {
                "number": "15",
                "title": "Safe to share",
                "status": STATUS_PLANNED,
                "headline": "Private by default, sustainable to change.",
                "user_value": (
                    "The product can be shared with a team: conversations are "
                    "private per user, anonymous writes are closed, changes "
                    "are tested before merge, and the system reports its own "
                    "health and cost."
                ),
                "proof": "A security checklist, enforced CI and a successful restore drill.",
            },
        ],
    },
]

# Product-shaped priorities, derived from the two programs.
NOW_NEXT_LATER = [
    {
        "lane": "Now",
        "icon": "🗞️",
        "title": "Phase 12 — news as stories",
        "body": (
            "Measurement is now trustworthy (Phase 11 closed: paired gates, "
            "a human-calibrated judge, citation and refusal metrics). The "
            "current work groups related coverage into stories with source "
            "counts and reversible merges, then briefs and a since-last-run "
            "change feed. The cluster gate is 100 hand-labelled article "
            "pairs at precision and recall ≥ 0.85."
        ),
    },
    {
        "lane": "Next",
        "icon": "🔢",
        "title": "Phase 13 — exact answers",
        "body": (
            "Answer counts, lists, comparisons, and timelines precisely from "
            "a structured entity index with read-only tools, so numbers are "
            "queried rather than guessed from prose."
        ),
    },
    {
        "lane": "Later",
        "icon": "🗓️",
        "title": "Phases 14–15 — delivery and hardening",
        "body": (
            "Deliver a daily digest with watchlists and a counterpoint view, "
            "then harden access — private conversations, closed anonymous "
            "writes, enforced CI, and self-reported health and cost."
        ),
    },
]


def phase_counts():
    """Count phases by status across both programs (for the page header)."""
    counts = {STATUS_SHIPPED: 0, STATUS_IN_PROGRESS: 0, STATUS_PLANNED: 0}
    for program in PROGRAMS:
        for phase in program["phases"]:
            counts[phase["status"]] += 1
    return counts


def all_phases():
    """Flat list of every phase dict, in product order."""
    return [phase for program in PROGRAMS for phase in program["phases"]]


def current_phase():
    """The first phase in progress (the product's current focus)."""
    for phase in all_phases():
        if phase["status"] == STATUS_IN_PROGRESS:
            return phase
    return None