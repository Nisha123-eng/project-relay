from __future__ import annotations

from app.agents.drafter import attach_declared_citations
from app.core.contracts import DraftResult, RetrievalHit

HITS = [
    RetrievalHit(kb_id="NW-KB-01", title="Returns", text="Returns text", score=0.9),
    RetrievalHit(kb_id="NW-KB-02", title="Shipping", text="Shipping text", score=0.8),
]


def test_declared_citation_is_made_visible_without_inventing_a_source() -> None:
    draft = DraftResult(
        reply_text="Thanks for reaching out. We can help with that.",
        cited_kb_ids=["nw-kb-01", "NW-KB-99"],
    )
    fixed = attach_declared_citations(draft, HITS)
    assert fixed.reply_text.endswith("(NW-KB-01)")
    assert "NW-KB-99" not in fixed.reply_text
    assert fixed.cited_kb_ids == ["nw-kb-01", "NW-KB-99"]


def test_existing_inline_citation_is_left_alone() -> None:
    draft = DraftResult(
        reply_text="Unused items can be returned within 30 days (NW-KB-01).",
        cited_kb_ids=["NW-KB-01"],
    )
    assert attach_declared_citations(draft, HITS) is draft


def test_no_valid_declared_citation_leaves_the_draft_unchanged() -> None:
    draft = DraftResult(reply_text="Thanks for reaching out.", cited_kb_ids=["NW-KB-99"])
    assert attach_declared_citations(draft, HITS) is draft
