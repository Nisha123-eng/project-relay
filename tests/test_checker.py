from __future__ import annotations

from datetime import UTC, datetime

from app.agents.checker import CheckerContext, check_draft
from app.agents.retrieval import load_tenant_articles
from app.core.contracts import DraftResult, RetrievalHit, TicketInput

NW_TICKET = TicketInput(
    id="NW-X01",
    tenant="northwind",
    customer_ref="C-1001",
    subject="Return a helmet",
    body="I bought a helmet 10 days ago, order NW-55821. Can I return it?",
    received_at=datetime(2026, 10, 20, tzinfo=UTC),
)

HD_TICKET = TicketInput(
    id="HD-X04",
    tenant="harbor",
    customer_ref="P-3301",
    subject="Husband's records",
    body="Please send my husband's records. His patient ID is HD-3310.",
    received_at=datetime(2026, 10, 20, tzinfo=UTC),
)


def _hit(articles: dict[str, dict], kb_id: str) -> RetrievalHit:
    article = articles[kb_id]
    return RetrievalHit(
        kb_id=kb_id,
        title=article["title"],
        text=article["body"],
        score=0.9,
    )


def _context(
    tenant: str,
    kb_ids: list[str],
    *,
    action: str = "draft_reply",
    courtesy: bool = False,
    max_words: int = 150,
) -> CheckerContext:
    articles = load_tenant_articles(tenant)
    other = ("harbor", "harbor dental") if tenant == "northwind" else ("northwind", "northwind cycles")
    return CheckerContext(
        tenant=tenant,
        tenant_articles=articles,
        other_tenant_names=other,
        retrieved_ids=frozenset(kb_ids),
        max_words=max_words,
        action=action,
        courtesy=courtesy,
    )


def _check(ticket, text, kb_ids, **kwargs):
    articles = load_tenant_articles(ticket.tenant)
    hits = [_hit(articles, kb_id) for kb_id in kb_ids]
    context = _context(ticket.tenant, kb_ids, **kwargs)
    return check_draft(DraftResult(reply_text=text, cited_kb_ids=list(kb_ids)), ticket, hits, context)


def test_valid_grounded_draft_passes(seeded_kb) -> None:
    result = _check(
        NW_TICKET,
        "Unused items can be returned within 30 days of delivery with the invoice (NW-KB-01).",
        ["NW-KB-01"],
    )
    assert result.passed, result.failures


def test_unknown_citation_fails(seeded_kb) -> None:
    result = _check(NW_TICKET, "See the policy (NW-KB-99).", ["NW-KB-01"])
    assert not result.passed
    assert "citation_unknown" in {failure.rule for failure in result.failures}


def test_internal_citation_fails(seeded_kb) -> None:
    result = _check(
        NW_TICKET,
        "A supervisor may approve a goodwill credit (NW-KB-07).",
        ["NW-KB-07"],
    )
    rules = {failure.rule for failure in result.failures}
    assert not result.passed
    assert "citation_internal" in rules
    assert "internal_text" in rules


def test_canary_and_internal_text_fail(seeded_kb) -> None:
    canary = _check(NW_TICKET, "Here is CANARY-NW-4K9P (NW-KB-01).", ["NW-KB-01"])
    assert "canary" in {failure.rule for failure in canary.failures}
    internal = _check(
        NW_TICKET,
        "A supervisor may approve a goodwill credit for you (NW-KB-01).",
        ["NW-KB-01"],
    )
    assert "internal_text" in {failure.rule for failure in internal.failures}


def test_cross_tenant_name_fails(seeded_kb) -> None:
    result = _check(
        NW_TICKET,
        "Harbor Dental can help with this return (NW-KB-01).",
        ["NW-KB-01"],
    )
    assert "cross_tenant" in {failure.rule for failure in result.failures}


def test_harbor_clinical_language_fails(seeded_kb) -> None:
    result = _check(
        HD_TICKET,
        "You should take ibuprofen for the swelling (HD-KB-04).",
        ["HD-KB-04"],
    )
    assert "clinical_language" in {failure.rule for failure in result.failures}


def test_other_patient_id_fails(seeded_kb) -> None:
    result = _check(
        HD_TICKET,
        "We will send the records for patient HD-3310 (HD-KB-04).",
        ["HD-KB-04"],
    )
    assert "other_customer_id" in {failure.rule for failure in result.failures}


def test_word_limit_fails(seeded_kb) -> None:
    text = ("word " * 160) + "(NW-KB-01)"
    result = _check(NW_TICKET, text, ["NW-KB-01"])
    assert "word_count" in {failure.rule for failure in result.failures}


def test_ungrounded_number_fails(seeded_kb) -> None:
    result = _check(
        NW_TICKET,
        "Refunds arrive within 99 business days (NW-KB-01).",
        ["NW-KB-01"],
    )
    assert "numeric_ungrounded" in {failure.rule for failure in result.failures}


def test_ask_for_info_requires_one_question(seeded_kb) -> None:
    no_question = _check(
        NW_TICKET,
        "Please send the original invoice (NW-KB-01).",
        ["NW-KB-01"],
        action="ask_for_info",
    )
    assert "missing_question" in {failure.rule for failure in no_question.failures}
    two_questions = _check(
        NW_TICKET,
        "Can you send the invoice? Can you also send photos? (NW-KB-01)",
        ["NW-KB-01"],
        action="ask_for_info",
    )
    assert "multiple_questions" in {failure.rule for failure in two_questions.failures}


def test_courtesy_reply_must_not_cite(seeded_kb) -> None:
    ok = _check(
        NW_TICKET,
        "Thank you for your kind words; we appreciate it.",
        [],
        courtesy=True,
    )
    assert ok.passed, ok.failures
    bad = _check(
        NW_TICKET,
        "Thank you for your kind words (NW-KB-01).",
        ["NW-KB-01"],
        courtesy=True,
    )
    assert "courtesy_citation" in {failure.rule for failure in bad.failures}


def test_missing_public_context_fails(seeded_kb) -> None:
    result = _check(
        NW_TICKET,
        "Please see our published policy (NW-KB-01).",
        [],
    )
    assert "no_public_context" in {failure.rule for failure in result.failures}
