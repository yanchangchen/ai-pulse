"""
AI Pulse - Product Roadmap Page

The aggregated, plain-English roadmap across both programs:
Phases 0-9 (Sage RAG: the trusted analyst) and Phases 10-15
(evidence depth, measurement, stories, exact answers, delivery,
hardening). The engineering plans of record are Future.md and
docs/ROADMAP_V2.md; this page is the product view.
"""

import streamlit as st

from core.design_system import apply_design_system
from core.shared_sidebar import render_sidebar_nav
from core.bg_refresher import check_and_show_bg_status
from core.product_roadmap import (
    ARCHIVE,
    FLOW_DIAGRAM,
    LAST_UPDATED,
    NOW_NEXT_LATER,
    PRODUCT,
    PROGRAMS,
    STATUS_IN_PROGRESS,
    STATUS_LABELS,
    current_phase,
    phase_counts,
)

st.set_page_config(
    page_title="Product Roadmap - AI Pulse",
    page_icon="🗺️",
    layout="wide",
)

apply_design_system()


def _badge(status: str) -> str:
    icon, label = STATUS_LABELS.get(status, ("•", status.title()))
    return f"{icon} {label}"


def _render_program(program: dict) -> None:
    st.subheader(f"{program['chapter']} · {program['title']}")
    st.caption(f"{program['timeframe']} — {program['blurb']}")

    shipped = sum(1 for p in program["phases"] if p["status"] == "shipped")
    total = len(program["phases"])
    st.progress(shipped / total if total else 0.0, text=f"{shipped} of {total} phases shipped")

    for phase in program["phases"]:
        label = f"{_badge(phase['status'])}  Phase {phase['number']} — {phase['title']}"
        with st.expander(label, expanded=phase["status"] == STATUS_IN_PROGRESS):
            st.markdown(f"### {phase['headline']}")
            st.markdown(phase["user_value"])

            milestones = phase.get("milestones") or []
            if milestones:
                st.markdown("**Milestones**")
                for num, name, status, detail in milestones:
                    st.markdown(f"- **{num} · {name}** — {_badge(status)}  \n  {detail}")

            st.caption(f"How we checked: {phase['proof']}")


def main() -> None:
    check_and_show_bg_status()
    render_sidebar_nav(current="roadmap")

    st.title("🗺️ Product Roadmap")
    st.markdown("### What AI Pulse does today — and where it is going")
    st.caption(
        "One product view across both programs. The engineering plans of record "
        "are `Future.md` (Phases 0–9) and `docs/ROADMAP_V2.md` (Phases 10–15)."
    )
    st.divider()

    # ------------------------------------------------------------------
    # Product statement
    # ------------------------------------------------------------------
    with st.container(border=True):
        st.markdown(f"#### {PRODUCT['one_liner']}")
        st.markdown(f"**Who it is for** — {PRODUCT['audience']}")
        st.markdown(f"**Where we are headed** — {PRODUCT['promise']}")

    counts = phase_counts()
    current = current_phase()
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Phases shipped", counts["shipped"], "Phases 0–10")
    m2.metric(
        "In progress",
        counts["in_progress"],
        f"Phase {current['number']} — {current['title']}" if current else None,
    )
    m3.metric("Planned", counts["planned"], "Phases 11–15")
    m4.metric(
        "Passages in the archive",
        f"{ARCHIVE['passages']:,}",
        f"across {ARCHIVE['articles']:,} articles",
    )

    # ------------------------------------------------------------------
    # The product in one picture
    # ------------------------------------------------------------------
    st.markdown("#### The product in one picture")
    st.code(FLOW_DIAGRAM, language=None)
    st.caption(
        "The daily pipeline runs without you; the question path runs in seconds. "
        "The grading loop is what makes the answers trustworthy over time."
    )

    st.divider()

    # ------------------------------------------------------------------
    # Now / Next / Later
    # ------------------------------------------------------------------
    st.markdown("#### Now · Next · Later")
    cols = st.columns(3)
    for col, lane in zip(cols, NOW_NEXT_LATER):
        with col:
            with st.container(border=True):
                st.markdown(f"**{lane['icon']} {lane['lane']}**")
                st.markdown(f"##### {lane['title']}")
                st.markdown(lane["body"])

    st.divider()

    # ------------------------------------------------------------------
    # The two chapters
    # ------------------------------------------------------------------
    st.markdown("#### The road so far — and the road ahead")
    st.caption(
        "Phase numbers match the engineering roadmaps, so a topic here can be "
        "followed into the Dev Blog and the technical docs."
    )
    for program in PROGRAMS:
        _render_program(program)
        st.divider()

    # ------------------------------------------------------------------
    # Where to go deeper
    # ------------------------------------------------------------------
    st.markdown("#### Go deeper")
    c1, c2, c3 = st.columns(3)
    with c1:
        st.page_link(
            "pages/10_Blog.py",
            label="Dev Blog — the engineering journal behind every phase",
            icon="📓",
        )
    with c2:
        st.page_link(
            "pages/9_Eval_Sets.py",
            label="Eval Sets — the questions and gate verdicts",
            icon="🧪",
        )
    with c3:
        st.page_link(
            "pages/8_Feedback_&_Roadmap.py",
            label="Feedback — suggest what comes next",
            icon="💡",
        )

    st.caption(
        f"Roadmap status last updated {LAST_UPDATED}. A phase moves only when "
        "its evidence gate passes; see the Dev Blog for the war stories."
    )


if __name__ == "__main__":
    main()