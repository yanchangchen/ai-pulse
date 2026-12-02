"""Tests for core/sage_conversations.py — saving, listing, retrieving, deleting,
and exporting persistent Sage conversation threads."""

import pytest
from unittest.mock import patch, MagicMock
from pathlib import Path
import tempfile
import json

from core.sage_conversations import (
    save_conversation,
    get_conversation,
    list_saved_conversations,
    delete_conversation,
    export_conversation_markdown,
)


@pytest.fixture
def temp_conv_file(tmp_path):
    conv_file = tmp_path / "sage_conversations.json"
    with patch("core.sage_conversations.CONVERSATIONS_FILE", conv_file):
        yield conv_file


def test_save_and_get_conversation(temp_conv_file):
    messages = [
        {"role": "user", "content": "What are the latest breakthroughs in agentic AI?"},
        {"role": "assistant", "content": "1. Factual Account... 2. My read on this..."},
    ]
    cid = save_conversation(
        messages=messages,
        title="Agentic Breakthroughs",
        theme_filter="Agentic Systems",
        period_label="Last 30 Days",
    )
    assert cid is not None

    conv = get_conversation(cid)
    assert conv is not None
    assert conv["title"] == "Agentic Breakthroughs"
    assert conv["theme_filter"] == "Agentic Systems"
    assert conv["period_label"] == "Last 30 Days"
    assert len(conv["messages"]) == 2


def test_auto_generate_title(temp_conv_file):
    messages = [
        {"role": "user", "content": "Explain how Nous Research trained the TST model on contiguous token bags"},
    ]
    cid = save_conversation(messages=messages)
    conv = get_conversation(cid)
    assert conv is not None
    assert "Nous Research" in conv["title"]


def test_list_saved_conversations(temp_conv_file):
    save_conversation(
        messages=[{"role": "user", "content": "Topic 1"}],
        title="Topic 1",
    )
    save_conversation(
        messages=[{"role": "user", "content": "Topic 2"}],
        title="Topic 2",
    )

    convs = list_saved_conversations()
    assert len(convs) == 2
    titles = [c["title"] for c in convs]
    assert "Topic 1" in titles
    assert "Topic 2" in titles


def test_delete_conversation(temp_conv_file):
    cid = save_conversation(
        messages=[{"role": "user", "content": "To be deleted"}],
        title="Delete Me",
    )
    assert get_conversation(cid) is not None

    deleted = delete_conversation(cid)
    assert deleted is True
    assert get_conversation(cid) is None


def test_export_conversation_markdown(temp_conv_file):
    messages = [
        {"role": "user", "content": "What happened with Claude Opus 4.7?"},
        {"role": "assistant", "content": "Anthropic announced Claude Opus 4.7 on July 10."},
    ]
    md = export_conversation_markdown(
        title="Claude Opus Inquiry",
        messages=messages,
        theme_filter="AI Models",
        period_label="July 2026",
    )
    assert "# 🔮 Sage Research Report: Claude Opus Inquiry" in md
    assert "Claude Opus 4.7" in md
    assert "👤 User" in md
    assert "🔮 Sage" in md
    assert "AI Models" in md


def test_supabase_preferred_when_available(temp_conv_file):
    mock_mgr = MagicMock()
    mock_mgr.is_available.return_value = True
    mock_mgr.save_sage_conversation.return_value = {"id": "sb-123", "title": "Cloud Saved"}
    mock_mgr.get_sage_conversations.return_value = [
        {"id": "sb-123", "title": "Cloud Saved", "updated_at": "2026-09-30", "message_count": 2}
    ]
    mock_mgr.get_sage_conversation_by_id.return_value = {
        "id": "sb-123",
        "title": "Cloud Saved",
        "messages": [{"role": "user", "content": "test"}],
    }
    mock_mgr.delete_sage_conversation.return_value = True

    with patch("core.supabase_client.get_supabase_manager", return_value=mock_mgr):
        cid = save_conversation(
            messages=[{"role": "user", "content": "test"}],
            title="Cloud Saved",
        )
        assert cid == "sb-123"
        mock_mgr.save_sage_conversation.assert_called_once()

        convs = list_saved_conversations()
        assert len(convs) == 1
        assert convs[0]["id"] == "sb-123"

        single = get_conversation("sb-123")
        assert single["title"] == "Cloud Saved"

        del_ok = delete_conversation("sb-123")
        assert del_ok is True
        mock_mgr.delete_sage_conversation.assert_called_once_with("sb-123")


# ---------------------------------------------------------------------------
# Phase 9.3 — resolved scope persistence
# ---------------------------------------------------------------------------

def test_scope_roundtrip_local(temp_conv_file):
    cid = save_conversation(
        messages=[{"role": "user", "content": "q"}],
        title="Scope Thread",
        theme_filter="Robotics & Embodied AI",
        period_label="🗓️ Custom Date Range",
        date_from="2026-09-01",
        date_to="2026-10-01",
        source_filter="OpenAI Blog",
    )
    conv = get_conversation(cid)
    assert conv["date_from"] == "2026-09-01"
    assert conv["date_to"] == "2026-10-01"
    assert conv["source_filter"] == "OpenAI Blog"


def test_scope_passed_to_supabase(temp_conv_file):
    mock_mgr = MagicMock()
    mock_mgr.is_available.return_value = True
    mock_mgr.save_sage_conversation.return_value = {"id": "sb-scope"}
    with patch("core.supabase_client.get_supabase_manager", return_value=mock_mgr):
        save_conversation(
            messages=[{"role": "user", "content": "q"}],
            date_from="2026-09-01",
            date_to="2026-10-01",
            source_filter="OpenAI Blog",
        )
    kwargs = mock_mgr.save_sage_conversation.call_args.kwargs
    assert kwargs["date_from"] == "2026-09-01"
    assert kwargs["date_to"] == "2026-10-01"
    assert kwargs["source_filter"] == "OpenAI Blog"


def test_scope_defaults_none_for_legacy_saves(temp_conv_file):
    cid = save_conversation(messages=[{"role": "user", "content": "q"}])
    conv = get_conversation(cid)
    assert conv["date_from"] is None
    assert conv["date_to"] is None
    assert conv["source_filter"] is None


# ---------------------------------------------------------------------------
# Phase 9.6 — enriched export
# ---------------------------------------------------------------------------

def test_export_includes_resolved_scope_and_reply_meta():
    msgs = [
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": "a", "answer_mode": "deep",
         "scope": {"theme": "Robotics", "period": "⚡ Last 7 Days", "source": None}},
    ]
    md = export_conversation_markdown(
        "T", msgs, theme_filter="Robotics", period_label="⚡ Last 7 Days",
        date_from="2026-11-25", date_to="2026-12-03", source_filter="OpenAI Blog",
    )
    assert "**Resolved Window:** 2026-11-25 → 2026-12-03" in md
    assert "**Source Scope:** OpenAI Blog" in md
    assert "mode: deep" in md
    assert "scope: Robotics · ⚡ Last 7 Days · All Sources" in md


def test_export_legacy_messages_unchanged_shape():
    md = export_conversation_markdown(
        "T", [{"role": "user", "content": "q"}, {"role": "assistant", "content": "a"}],
    )
    assert "**Source Scope:** All Sources" in md
    assert "Resolved Window" not in md
    assert "mode:" not in md

