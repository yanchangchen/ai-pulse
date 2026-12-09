"""Tests for Phase 10.2 — passage chunks (no network, no DB)."""
from core import chunker as ck
from core import embedding as emb


SETTINGS = {
    "chunking_enabled": True,
    "chunk_embedding_enabled": True,
    "chunk_min_tokens": 100,     # ~300 chars
    "chunk_max_tokens": 200,     # ~600 chars
    "chunk_overlap_ratio": 0.12,
    "chunk_max_per_article": 20,
    "chunk_chars_per_token": 3.0,
    "chunk_context_prefix_max_chars": 300,
    "chunk_embed_max_chars": 500,
    "chunk_backfill_limit": 5,
    "chunk_skip_sources": ["The Verge AI"],
}


def _article(content, **overrides):
    row = {
        "article_id": "11111111-1111-1111-1111-111111111111",
        "title": "Some Model Ships",
        "source_name": "AI Lab Blog",
        "theme_name": "Frontier Models",
        "published_at": "2026-12-01T00:00:00+00:00",
        "run_date": "2026-12-01",
        "content_text": content,
    }
    row.update(overrides)
    return row


def _sentence(i, words=10):
    return f"Sentence number {i} goes " + " ".join(f"w{i}.{w}" for w in range(words)) + "."


def _body(n_sentences, sep=" "):
    return sep.join(_sentence(i) for i in range(1, n_sentences + 1))


# ---------------------------------------------------------------------------
# split_sentences
# ---------------------------------------------------------------------------

def test_split_offsets_roundtrip_and_count():
    text = "First sentence here. Second one follows! Third? Fourth stays."
    spans = ck.split_sentences(text)
    assert len(spans) == 4
    for start, end in spans:
        assert text[start:end].strip() == text[start:end]  # already trimmed
        assert start < end
    assert [s for s, _ in spans] == sorted(s for s, _ in spans)


def test_split_keeps_titles_and_initials_acronyms():
    text = "Dr. No arrived in the U.S. territory today. He left home quietly."
    spans = ck.split_sentences(text)
    assert len(spans) == 2
    assert text[spans[0][0]:spans[0][1]].endswith("today.")


def test_split_newline_ends_segment():
    text = "One extracted block line\nAnother block line here"
    spans = ck.split_sentences(text)
    assert len(spans) == 2


def test_split_decimal_not_a_break():
    text = "The score rose to 4.5 points during the quarter. Investors cheered loudly."
    spans = ck.split_sentences(text)
    assert len(spans) == 2


def test_split_quoted_sentence_end():
    text = 'He said "stop now." Then he ran away fast. Nobody followed him.'
    spans = ck.split_sentences(text)
    assert len(spans) == 3


# ---------------------------------------------------------------------------
# build_chunks — pure construction
# ---------------------------------------------------------------------------

def test_short_article_is_one_chunk():
    built = ck.build_chunks(_article(_body(3)), SETTINGS)
    assert len(built["chunks"]) == 1
    assert not built["truncated"]


def test_chunk_sizes_within_bounds():
    built = ck.build_chunks(_article(_body(60)), SETTINGS)
    chunks = built["chunks"]
    assert len(chunks) > 1
    for c in chunks:
        assert 1 <= c["token_count"] <= SETTINGS["chunk_max_tokens"]
    for c in chunks[:-1]:  # tail may legitimately be small (merged if it fits)
        assert c["token_count"] >= SETTINGS["chunk_min_tokens"]


def test_chunk_text_is_exact_slice():
    content = _body(40)
    built = ck.build_chunks(_article(content), SETTINGS)
    for c in built["chunks"]:
        assert content[c["start_char"]:c["end_char"]] == c["text"]
        assert c["chunk_index"] == built["chunks"].index(c)


def test_chunks_overlap_at_sentence_boundaries():
    content = _body(40)
    chunks = ck.build_chunks(_article(content), SETTINGS)["chunks"]
    spans = set(ck.split_sentences(content))
    for prev, nxt in zip(chunks, chunks[1:]):
        assert nxt["start_char"] < prev["end_char"], "expected overlap"
        assert any(s == nxt["start_char"] for s, _ in spans), \
            "overlap must start at a sentence boundary"


def test_max_chunks_cap_sets_truncated():
    settings = dict(SETTINGS, chunk_max_per_article=2)
    built = ck.build_chunks(_article(_body(80)), settings)
    assert len(built["chunks"]) == 2
    assert built["truncated"]


def test_undersized_tail_merged_into_previous():
    short_tail = "Done."  # tiny final fragment
    content = _body(12) + " " + short_tail
    built = ck.build_chunks(_article(content), SETTINGS)
    last = built["chunks"][-1]
    assert last["text"].endswith(short_tail)


def test_oversize_sentence_hard_splits_at_words():
    run_on = "lorem " * 400  # one 2400-char 'sentence', no terminator
    built = ck.build_chunks(_article(run_on.strip()), SETTINGS)
    assert len(built["chunks"]) >= 3
    for c in built["chunks"]:
        assert c["token_count"] <= SETTINGS["chunk_max_tokens"]
        assert c["text"] == c["text"].strip()


def test_overlap_carryover_never_starts_an_overcap_chunk():
    """Regression (2026-12 drain): a hard-split piece as the overlap tail
    combined with the next segment produced chunks up to 1,147 tokens against
    an 800 cap.  Every chunk must respect the cap unconditionally."""
    # A 5-char sentence, then a 1,560-char run-on that hard-splits into
    # ~595/600/370-char pieces.  The tiny sentence + first piece fill one
    # chunk exactly; the old code then carried the 595-char piece into the
    # next chunk and appended the 600-char piece unchecked (1,195 chars).
    content = "Aaaa. " + ("lorem " * 260)
    built = ck.build_chunks(_article(content), SETTINGS)
    assert len(built["chunks"]) > 1
    for c in built["chunks"]:
        assert c["token_count"] <= SETTINGS["chunk_max_tokens"]
        assert content[c["start_char"]:c["end_char"]] == c["text"]


def test_all_chunks_respect_cap_on_mixed_content():
    """Property check: cap + exact slices across mixed synthetic shapes."""
    import random
    random.seed(7)
    for _ in range(5):
        parts = []
        for _ in range(random.randint(5, 40)):
            kind = random.random()
            if kind < 0.6:
                parts.append(_sentence(random.randint(1, 999)))
            elif kind < 0.8:
                parts.append("Section Heading")
            else:
                parts.append("x" * random.randint(50, 900))  # no spaces, no terminator
        content = "\n".join(parts)
        built = ck.build_chunks(_article(content), SETTINGS)
        for c in built["chunks"]:
            assert 0 < c["token_count"] <= SETTINGS["chunk_max_tokens"]
            assert content[c["start_char"]:c["end_char"]] == c["text"]


def test_heading_extends_prefix_of_later_chunks():
    content = _body(6) + "\nKey Results\n" + _body(12)
    built = ck.build_chunks(_article(content), SETTINGS)
    article_prefix = ck.build_article_prefix(_article(content))
    assert built["chunks"][0]["context_prefix"] == article_prefix
    assert any("Key Results" in c["context_prefix"] for c in built["chunks"][1:])


def test_article_prefix_parts_and_omissions():
    prefix = ck.build_article_prefix(
        {"title": "T", "source_name": "S", "published_at": "2026-12-01T10:00", "theme_name": ""},
        300,
    )
    assert prefix == "T · S · 2026-12-01"


def test_article_prefix_capped():
    prefix = ck.build_article_prefix({"title": "x" * 500}, 300)
    assert len(prefix) == 300


def test_embed_text_prefixed_and_capped():
    text = "y" * 4000
    embed = ck.compose_chunk_embed_text("Prefix line", text, 500)
    assert embed.startswith("Prefix line\n")
    assert len(embed) <= 500


def test_embed_text_no_prefix():
    assert ck.compose_chunk_embed_text("", "Some text here.", 500) == "Some text here."


def test_empty_content_no_chunks():
    assert ck.build_chunks(_article("   "), SETTINGS) == {"chunks": [], "truncated": False}


# ---------------------------------------------------------------------------
# DB-driven chunk loop (fake manager)
# ---------------------------------------------------------------------------

class FakeChunkManager:
    def __init__(self, pages, unembedded=(), reembed_pages=()):
        self.pages = list(pages)
        self.unembedded = list(unembedded)
        self.reembed_pages = list(reembed_pages)
        self.inserted = []
        self.embed_updates = []
        self.last_backfill_kwargs = {}

    def get_articles_for_chunk_backfill(
        self, limit, source_filter=None, skip_sources=None
    ):
        self.last_backfill_kwargs = {
            "source_filter": source_filter, "skip_sources": skip_sources,
        }
        return self.pages.pop(0) if self.pages else []

    def insert_article_chunks(self, rows):
        self.inserted.append(rows)
        return True

    def get_unembedded_chunks(self, limit):
        return self.unembedded[:limit]

    def update_chunk_embedding(self, chunk_id, embedding, embedding_model):
        self.embed_updates.append((chunk_id, len(embedding), embedding_model))
        return True

    def get_chunks_for_reembedding(self, limit, offset=0, exclude_model=None):
        return self.reembed_pages.pop(0) if self.reembed_pages else []


def _patch_chunk_settings(monkeypatch, settings=None):
    monkeypatch.setattr(ck, "_settings", lambda: dict(settings or SETTINGS))


def test_chunk_unchunked_writes_full_rows(monkeypatch):
    _patch_chunk_settings(monkeypatch)
    manager = FakeChunkManager([[_article(_body(40))]])
    res = ck.chunk_unchunked_articles(limit=5, manager=manager)
    assert res["articles"] == 1 and res["chunks"] >= 2
    rows = manager.inserted[0]
    for r in rows:
        assert r["article_id"]
        assert r["run_date"] == "2026-12-01"
        assert r["truncated"] in (True, False)
        # Storage-gate decision: the embed string is derived, never stored.
        assert "embed_text" not in r


def test_skip_sources_policy_from_settings(monkeypatch):
    _patch_chunk_settings(monkeypatch)
    manager = FakeChunkManager([[]])
    ck.chunk_unchunked_articles(limit=5, manager=manager)
    assert manager.last_backfill_kwargs["skip_sources"] == ["The Verge AI"]


def test_skip_sources_comma_string_normalised(monkeypatch):
    _patch_chunk_settings(monkeypatch, dict(SETTINGS, chunk_skip_sources="A, B ,,C"))
    manager = FakeChunkManager([[]])
    ck.chunk_unchunked_articles(limit=5, manager=manager)
    assert manager.last_backfill_kwargs["skip_sources"] == ["A", "B", "C"]


def test_skip_sources_override_empty_disables(monkeypatch):
    _patch_chunk_settings(monkeypatch)
    manager = FakeChunkManager([[]])
    ck.chunk_unchunked_articles(limit=5, skip_sources=[], manager=manager)
    assert manager.last_backfill_kwargs["skip_sources"] is None  # SQL NULL = all in


def test_chunk_dry_run_writes_nothing(monkeypatch):
    _patch_chunk_settings(monkeypatch)
    manager = FakeChunkManager([[_article(_body(40))]])
    res = ck.chunk_unchunked_articles(limit=5, dry_run=True, manager=manager)
    assert res["articles"] == 1 and res["chunks"] >= 2
    assert manager.inserted == []


def test_chunk_kill_switch(monkeypatch):
    _patch_chunk_settings(monkeypatch, dict(SETTINGS, chunking_enabled=False))
    manager = FakeChunkManager([[_article(_body(40))]])
    res = ck.chunk_unchunked_articles(limit=5, manager=manager)
    assert res.get("disabled") == 1
    assert manager.inserted == []


def test_chunk_without_supabase(monkeypatch):
    _patch_chunk_settings(monkeypatch)
    res = ck.chunk_unchunked_articles(limit=5, manager=None)  # conftest pins offline stub
    assert res.get("supabase_unavailable") == 1


def test_backfill_chunks_drains_until_empty(monkeypatch):
    _patch_chunk_settings(monkeypatch)
    manager = FakeChunkManager(
        [[_article(_body(40))], [_article(_body(1), article_id="2" * 32)]]
    )
    res = ck.backfill_chunks(manager=manager)
    assert res["articles"] == 2
    assert len(manager.inserted) == 2


def test_backfill_chunks_total_limit_respected(monkeypatch):
    _patch_chunk_settings(monkeypatch, dict(SETTINGS, chunk_backfill_limit=5))
    manager = FakeChunkManager(
        [[_article(_body(40))], [_article(_body(40))], [_article(_body(40))]]
    )
    res = ck.backfill_chunks(total_limit=1, manager=manager)  # stop after one article
    assert res["articles"] == 1
    assert len(manager.inserted) == 1


# ---------------------------------------------------------------------------
# Chunk embedding (core/embedding.py additions)
# ---------------------------------------------------------------------------

def _patch_embed_settings(monkeypatch, chunk_settings=None, embed_settings=None):
    import config.settings as cs
    monkeypatch.setattr(cs, "get_chunk_settings", lambda: dict(
        chunk_settings or SETTINGS
    ))
    monkeypatch.setattr(cs, "get_embedding_settings", lambda: dict(
        {"embedding_enabled": True, "embedding_batch_size": 2,
         "embedding_dimensions": 768, "embedding_backfill_sleep": 0},
        **(embed_settings or {}),
    ))


def test_embed_unembedded_chunks_writes_vectors(monkeypatch):
    _patch_embed_settings(monkeypatch)
    monkeypatch.setattr(emb, "_gateway_ready", lambda: True)
    monkeypatch.setattr(emb, "_preferred_embedding_model", lambda k: None)
    monkeypatch.setattr(
        emb, "embed_texts",
        lambda texts, dimensions=768, preferred_model=None: (
            [[0.5] * 768 for _ in texts], "@cf/baai/bge-base-en-v1.5",
        ),
    )
    manager = FakeChunkManager(
        [],
        unembedded=[
            {"id": "c1", "context_prefix": "Prefix", "text": "Head of chunk"},
            {"id": "c2", "context_prefix": "P", "text": "Body text here."},
        ],
    )
    n = emb.embed_unembedded_chunks(limit=10, manager=manager)
    assert n == 2
    assert [u[0] for u in manager.embed_updates] == ["c1", "c2"]
    assert all(u[1] == 768 and u[2] == "@cf/baai/bge-base-en-v1.5"
               for u in manager.embed_updates)


def test_embed_chunks_batch_mismatch_skips(monkeypatch):
    _patch_embed_settings(monkeypatch)
    monkeypatch.setattr(emb, "_gateway_ready", lambda: True)
    monkeypatch.setattr(emb, "_preferred_embedding_model", lambda k: None)
    monkeypatch.setattr(emb, "embed_texts", lambda *a, **k: ([], None))
    manager = FakeChunkManager(
        [], unembedded=[{"id": "c1", "context_prefix": "", "text": "x"}]
    )
    assert emb.embed_unembedded_chunks(limit=10, manager=manager) == 0
    assert manager.embed_updates == []


def test_embed_chunks_kill_switches(monkeypatch):
    _patch_embed_settings(monkeypatch, dict(SETTINGS, chunk_embedding_enabled=False))
    monkeypatch.setattr(emb, "_gateway_ready", lambda: True)
    manager = FakeChunkManager([], unembedded=[{"id": "c1", "embed_text": "x"}])
    assert emb.embed_unembedded_chunks(limit=10, manager=manager) == 0
    _patch_embed_settings(monkeypatch, dict(SETTINGS, chunking_enabled=False))
    assert emb.embed_unembedded_chunks(limit=10, manager=manager) == 0


def test_reembed_chunks_resumes_and_writes(monkeypatch):
    _patch_embed_settings(monkeypatch)
    monkeypatch.setattr(emb, "_gateway_ready", lambda: True)
    monkeypatch.setattr(emb, "_preferred_embedding_model", lambda k: None)
    monkeypatch.setattr(
        emb, "embed_texts",
        lambda texts, dimensions=768, preferred_model=None: (
            [[0.1] * 768 for _ in texts], "target-model",
        ),
    )
    manager = FakeChunkManager(
        [],
        reembed_pages=[
            [
                {"id": "r1", "context_prefix": "P", "text": "first passage"},
                {"id": "r2", "context_prefix": "P", "text": "second passage"},
            ],
        ],
    )
    n = emb.reembed_chunks(between_batches_sleep=0, manager=manager)
    assert n == 2
    assert [u[0] for u in manager.embed_updates] == ["r1", "r2"]
    assert all(u[2] == "target-model" for u in manager.embed_updates)


def test_backfill_chunk_embeddings_drains(monkeypatch):
    _patch_embed_settings(monkeypatch)
    calls = []

    def fake_embed(limit=50, manager=None):
        calls.append(limit)
        return min(limit, 3) if len(calls) < 3 else 0

    monkeypatch.setattr(emb, "embed_unembedded_chunks", fake_embed)
    total = emb.backfill_chunk_embeddings(
        batch_size=2, between_batches_sleep=0, manager=object()
    )
    assert total == 4  # two passes of 2, third returns 0 → drained
    assert len(calls) == 3
