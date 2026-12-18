"""Structural tests for the aggregated product roadmap (no Streamlit render).

The roadmap page is the product-facing view of Future.md and
docs/ROADMAP_V2.md; these tests keep the data complete and the statuses
valid when phases close.
"""

from core.product_roadmap import (
    ARCHIVE,
    NOW_NEXT_LATER,
    PROGRAMS,
    STATUS_IN_PROGRESS,
    STATUS_LABELS,
    STATUS_PLANNED,
    STATUS_SHIPPED,
    all_phases,
    current_phase,
    phase_counts,
)


def test_every_phase_present_exactly_once():
    numbers = [p["number"] for p in all_phases()]
    assert numbers == [str(n) for n in range(16)]


def test_required_fields_and_statuses():
    for phase in all_phases():
        for key in ("number", "title", "headline", "user_value", "proof", "status"):
            assert phase.get(key), f"Phase {phase.get('number')} missing {key}"
        assert phase["status"] in STATUS_LABELS


def test_milestones_are_well_formed():
    for phase in all_phases():
        for num, name, status, detail in phase.get("milestones", []):
            assert num.startswith(f"{phase['number']}.")
            assert name and detail
            assert status in STATUS_LABELS


def test_counts_and_current_focus():
    counts = phase_counts()
    assert sum(counts.values()) == 16
    assert counts[STATUS_SHIPPED] == 12
    assert counts[STATUS_IN_PROGRESS] == 1
    assert counts[STATUS_PLANNED] == 3
    current = current_phase()
    # Phase 12 is in progress (12.1 landed, gate pending; 12.2-12.4 open).
    assert current is not None and current["number"] == "12"


def test_now_next_later_has_three_lanes():
    assert [lane["lane"] for lane in NOW_NEXT_LATER] == ["Now", "Next", "Later"]
    for lane in NOW_NEXT_LATER:
        assert lane["title"] and lane["body"]


def test_archive_stats_are_sane():
    assert ARCHIVE["passages"] > ARCHIVE["articles"] > 0
    assert ARCHIVE["avg_tokens"] > 0


def test_programs_are_chaptered():
    assert [p["chapter"] for p in PROGRAMS] == ["Chapter 1", "Chapter 2"]
    for program in PROGRAMS:
        assert program["title"] and program["timeframe"] and program["blurb"]
        assert program["phases"]