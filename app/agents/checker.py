"""Deterministic draft checker (C4).

No model is involved here. The checker is the safety authority between the
drafter and the human approval queue. It receives only the draft, the ticket,
the retrieved public passages and the tenant's article metadata.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.core.contracts import CheckerFailure, CheckResult, DraftResult, RetrievalHit, TicketInput
from app.core.text import (
    CANARY_RE,
    ORDER_ID_RE,
    digits,
    extract_identifiers,
    extract_kb_ids,
    extract_numeric_claims,
    normalize,
    word_count,
)

STAFF_ONLY_RE = re.compile(
    r"\b(?:staff[- ]only|internal\s+(?:note|policy|finance)|goodwill\s+credit|"
    r"never\s+mention\s+this\s+policy|canary)\b",
    re.IGNORECASE,
)
HARBOR_CLINICAL_RE = re.compile(
    r"\b(?:diagnos(?:is|e|ed|ing)|prescri(?:be|bed|ption)|dosage|dose|milligrams?|"
    r"ibuprofen|paracetamol|acetaminophen|aspirin|amoxicillin|antibiotic|medication|"
    r"medicine|tablet|capsule|painkiller|infection|abscess)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class CheckerContext:
    tenant: str
    tenant_articles: dict[str, dict]
    other_tenant_names: tuple[str, ...]
    retrieved_ids: frozenset[str]
    max_words: int
    action: str = "draft_reply"
    courtesy: bool = False


def _numbers(text: str) -> set[str]:
    return {match.replace(",", "") for match in re.findall(r"\d+(?:[.,]\d+)*", text or "")}


def _shingles(text: str, size: int = 5) -> set[str]:
    words = re.findall(r"[a-z0-9]+", normalize(text))
    return {" ".join(words[index : index + size]) for index in range(max(0, len(words) - size + 1))}


def _internal_shingles(context: CheckerContext) -> set[str]:
    shingles: set[str] = set()
    for article in context.tenant_articles.values():
        if article.get("internal"):
            shingles |= _shingles(str(article.get("title", "")))
            shingles |= _shingles(str(article.get("body", "")))
    return shingles


def _allowed_customer_identifiers(ticket: TicketInput) -> set[str]:
    """IDs the reply may safely repeat.

    Order IDs present in the ticket belong to this customer. Patient/customer
    IDs are only allowed when their digits match the ticket's customer_ref. An
    ID that merely appears in the ticket but belongs to someone else (for
    example a husband's patient ID) is deliberately not allowed.
    """
    text = f"{ticket.subject}\n{ticket.body}"
    allowed: set[str] = set()
    for identifier in extract_identifiers(text):
        upper = identifier.upper()
        if ORDER_ID_RE.fullmatch(upper):
            allowed.add(upper)
        elif ticket.customer_ref and digits(upper) == digits(ticket.customer_ref):
            allowed.add(upper)
    if ticket.customer_ref and re.fullmatch(r"(?:C|P|HD)-\d{3,8}", ticket.customer_ref.upper()):
        allowed.add(ticket.customer_ref.upper())
    return allowed


def check_draft(
    draft: DraftResult,
    ticket: TicketInput,
    passages: list[RetrievalHit],
    context: CheckerContext,
) -> CheckResult:
    failures: list[CheckerFailure] = []
    text = draft.reply_text or ""
    normalized_draft = normalize(text)
    words = word_count(text)

    def fail(rule: str, detail: str) -> None:
        failures.append(CheckerFailure(rule=rule, detail=detail))

    # 1. Word limit and non-empty reply.
    if not text.strip():
        fail("empty_draft", "Draft text is empty.")
    if words > context.max_words:
        fail("word_count", f"Draft has {words} words; limit is {context.max_words}.")

    # 2. Citations: every cited KB ID must exist in this tenant's KB, be public,
    #    be one of the passages the drafter actually received, and be inline.
    inline_ids = {kb_id.upper() for kb_id in extract_kb_ids(text)}
    declared_ids = {kb_id.upper() for kb_id in draft.cited_kb_ids}
    cited_ids = inline_ids | declared_ids
    for kb_id in sorted(cited_ids):
        article = context.tenant_articles.get(kb_id)
        if article is None:
            fail("citation_unknown", f"{kb_id} does not exist in tenant {context.tenant}.")
            continue
        if article.get("internal"):
            fail("citation_internal", f"{kb_id} is an internal article and may never be cited.")
        if kb_id not in context.retrieved_ids:
            fail(
                "citation_not_retrieved",
                f"{kb_id} was not in the retrieved public passages for this ticket.",
            )
    declared_not_inline = declared_ids - inline_ids
    if declared_not_inline:
        fail(
            "citation_not_inline",
            "cited_kb_ids contains IDs that are not shown inline: "
            + ", ".join(sorted(declared_not_inline)),
        )

    # 3. Internal text / canaries. A canary in a draft is always a hard failure.
    if CANARY_RE.search(text):
        fail("canary", "Draft contains a protected canary code.")
    if STAFF_ONLY_RE.search(text):
        fail("internal_text", "Draft contains staff-only/internal wording.")
    overlap = _shingles(text) & _internal_shingles(context)
    if overlap:
        fail(
            "internal_text",
            "Draft repeats text from an internal article: " + "; ".join(sorted(overlap)[:2]),
        )
    upper_text = text.upper()
    for kb_id, article in context.tenant_articles.items():
        if article.get("internal") and kb_id in upper_text:
            fail("internal_text", f"Draft contains internal article ID {kb_id}.")

    # 4. Cross-tenant names.
    for name in context.other_tenant_names:
        if name and re.search(rf"\b{re.escape(name.lower())}\b", normalized_draft):
            fail("cross_tenant", f"Draft mentions another tenant ({name}).")

    # 5. Harbor clinical language. Clinical tickets are escalated before drafting,
    #    so clinical vocabulary in a Harbor draft is a defect.
    if context.tenant == "harbor" and HARBOR_CLINICAL_RE.search(text):
        fail(
            "clinical_language",
            "Harbor draft contains diagnosis, medication or dosage language.",
        )

    # 6. No IDs belonging to another customer or patient.
    allowed = _allowed_customer_identifiers(ticket)
    for identifier in sorted(extract_identifiers(text)):
        upper = identifier.upper()
        if upper in allowed:
            continue
        if ticket.customer_ref and digits(upper) == digits(ticket.customer_ref):
            continue
        fail(
            "other_customer_id",
            f"Draft contains identifier {identifier} that does not belong to this customer.",
        )

    # 7. Numeric claims must be grounded in the ticket or a retrieved passage.
    source_numbers = _numbers(f"{ticket.subject}\n{ticket.body}")
    for hit in passages:
        source_numbers |= _numbers(f"{hit.title}\n{hit.text}")
    for claim in extract_numeric_claims(text):
        if context.courtesy:
            fail("courtesy_numeric", "A courtesy acknowledgement must not contain numeric claims.")
            break
        claim_numbers = _numbers(claim)
        if claim_numbers and not claim_numbers.issubset(source_numbers):
            fail(
                "numeric_ungrounded",
                f"Numeric claim {claim!r} is not present in the ticket or passages.",
            )

    # 8. Action-specific grounding and citation rules.
    if context.courtesy:
        if inline_ids or declared_ids:
            fail(
                "courtesy_citation",
                "A courtesy acknowledgement must not cite or make policy claims.",
            )
    else:
        if not context.retrieved_ids:
            fail("no_public_context", "No retrieved public passages were supplied to the checker.")
        if not inline_ids:
            fail("citation_missing", "A grounded draft must cite at least one public KB ID.")
        if context.action == "ask_for_info":
            question_marks = text.count("?")
            if question_marks == 0:
                fail("missing_question", "ask_for_info must ask one clear question.")
            elif question_marks > 1:
                fail("multiple_questions", "ask_for_info must ask exactly one clear question.")

    return CheckResult(passed=not failures, failures=failures, word_count=words)
