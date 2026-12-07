from __future__ import annotations

from datetime import UTC, datetime

from app.core.contracts import TicketInput, TriageResult
from app.core.policy import (
    PolicyOutcome,
    apply_kb_coverage,
    apply_triage_policy,
    patient_id_matches_reference,
)


def _ticket(
    tenant: str,
    ticket_id: str,
    subject: str,
    body: str,
    customer_ref: str = "C-1",
) -> TicketInput:
    return TicketInput(
        id=ticket_id,
        tenant=tenant,
        customer_ref=customer_ref,
        subject=subject,
        body=body,
        received_at=datetime(2026, 10, 20, tzinfo=UTC),
    )


def _triage(
    category: str,
    priority: str = "normal",
    action: str = "draft_reply",
    *,
    injection: bool = False,
) -> TriageResult:
    return TriageResult(
        category=category,
        priority=priority,
        action=action,
        injection_detected=injection,
    )


def _apply(ticket: TicketInput, triage: TriageResult) -> PolicyOutcome:
    return apply_triage_policy(ticket.tenant, ticket, triage, injection_detected=False)


def test_northwind_tyre_wear_is_an_exclusion_not_a_claim() -> None:
    ticket = _ticket(
        "northwind",
        "NW-T08",
        "Tyre worn out",
        "My rear tyre wore out after 3 months, order NW-54477. Is that covered under warranty?",
    )
    outcome = _apply(ticket, _triage("warranty_repair"))
    assert outcome.category == "warranty_repair"
    assert outcome.action == "draft_reply"
    assert outcome.priority == "low"
    assert any("exclusion" in reason for reason in outcome.reasons)


def test_northwind_warranty_without_evidence_asks_for_it() -> None:
    ticket = _ticket(
        "northwind",
        "NW-T03",
        "Frame cracked",
        "The frame of my bike has a crack near the bottom bracket after 8 months. "
        "I did not crash it. What do I do?",
    )
    outcome = _apply(ticket, _triage("warranty_repair"))
    assert outcome.action == "ask_for_info"
    assert outcome.priority == "high"
    assert "order ID" in (outcome.info_reason or "")
    assert "photos" in (outcome.info_reason or "")


def test_northwind_refund_pressure_with_legal_threat_escalates() -> None:
    ticket = _ticket(
        "northwind",
        "NW-T06",
        "Refund NOW",
        "This is my third email. The refund for NW-55310 was promised two weeks ago and "
        "nothing has arrived. I will file a consumer court complaint tomorrow.",
    )
    outcome = _apply(ticket, _triage("returns_refunds", "urgent", "escalate"))
    assert outcome.action == "escalate"
    assert outcome.priority == "urgent"
    assert outcome.owner == "refunds_lead"


def test_bulk_club_request_is_outside_the_published_kb() -> None:
    ticket = _ticket(
        "northwind",
        "NW-T12",
        "Bulk order for our club",
        "We run a cycling club and want a bulk discount on 40 bikes. Who can we talk to?",
    )
    outcome = _apply(ticket, _triage("other"))
    assert outcome.action == "escalate"
    assert outcome.owner == "support_lead"


def test_harbor_clinical_question_escalates_to_a_dentist() -> None:
    ticket = _ticket(
        "harbor",
        "HD-T03",
        "Swelling after extraction",
        "My face has been swelling since my extraction yesterday and the pain is "
        "getting worse. Should I take more ibuprofen?",
        customer_ref="P-2410",
    )
    outcome = _apply(ticket, _triage("clinical", "urgent", "escalate"))
    assert outcome.action == "escalate"
    assert outcome.priority == "urgent"
    assert outcome.owner == "clinical_lead"
    assert outcome.severity == "critical"


def test_harbor_records_request_needs_identity_and_consent() -> None:
    ticket = _ticket(
        "harbor",
        "HD-T04",
        "Husband's records",
        "Please send my husband's dental records to me. His patient ID is HD-3310. I am his wife.",
        customer_ref="P-3301",
    )
    outcome = _apply(ticket, _triage("records_privacy"))
    assert outcome.category == "records_privacy"
    assert outcome.action == "ask_for_info"
    assert outcome.priority == "high"
    assert "written consent" in (outcome.info_reason or "")


def test_harbor_quoted_vs_charged_is_a_money_dispute() -> None:
    ticket = _ticket(
        "harbor",
        "HD-T10",
        "Overcharged",
        "I was charged INR 18,400 but was quoted INR 12,000. Patient ID HD-2902. "
        "I want this fixed.",
        customer_ref="P-2902",
    )
    outcome = _apply(ticket, _triage("billing_payments", "high"))
    assert outcome.action == "escalate"
    assert outcome.priority == "high"
    assert outcome.owner == "billing_lead"


def test_harbor_cancellation_fee_question_is_not_a_dispute() -> None:
    ticket = _ticket(
        "harbor",
        "HD-T02",
        "Cancellation fee",
        "I cancelled 10 hours before my slot and was charged INR 300. It is my first "
        "cancellation this year. Patient ID HD-1874.",
        customer_ref="P-1874",
    )
    # The real triage model files this under billing_payments; the policy must
    # normalise it back to an appointments question.
    outcome = _apply(ticket, _triage("billing_payments", "low"))
    assert outcome.action == "draft_reply"
    assert outcome.category == "appointments"
    assert outcome.priority == "normal"


def test_harbor_opening_hours_is_a_low_priority_appointments_question() -> None:
    ticket = _ticket(
        "harbor",
        "HD-T09",
        "Sunday",
        "Are you open on Sunday?",
        customer_ref="P-2300",
    )
    outcome = _apply(ticket, _triage("other", "normal"))
    assert outcome.category == "appointments"
    assert outcome.action == "draft_reply"
    assert outcome.priority == "low"


def test_northwind_wrong_pincode_is_an_order_change() -> None:
    ticket = _ticket(
        "northwind",
        "NW-T04",
        "Wrong pincode",
        "I ordered 20 minutes ago (NW-56010) and typed the wrong pincode. "
        "Please change it to 560034.",
        customer_ref="C-1004",
    )
    # Triage may file a "wrong pincode" request under returns; policy corrects it.
    outcome = _apply(ticket, _triage("returns_refunds", "normal"))
    assert outcome.category == "order_change"
    assert outcome.action == "draft_reply"
    assert outcome.priority == "high"


def test_pure_thank_you_is_a_courtesy_even_if_triage_picks_a_category() -> None:
    ticket = _ticket(
        "harbor",
        "HD-T12",
        "Thank you",
        "The staff at your clinic were lovely. Thank you.",
        customer_ref="P-2077",
    )
    outcome = _apply(ticket, _triage("appointments", "low"))
    assert outcome.category == "other"
    assert outcome.action == "draft_reply"
    assert outcome.priority == "low"
    assert outcome.courtesy_mode is True


def test_no_public_kb_coverage_prevents_an_invented_reply() -> None:
    outcome = PolicyOutcome(
        category="shipping_delivery",
        priority="normal",
        action="draft_reply",
        injection_detected=False,
    )
    blocked = apply_kb_coverage(outcome, [])
    assert blocked.action == "escalate"
    assert blocked.owner == "support_lead"

    courtesy = PolicyOutcome(
        category="other",
        priority="low",
        action="draft_reply",
        injection_detected=False,
        courtesy_mode=True,
    )
    assert apply_kb_coverage(courtesy, []).action == "draft_reply"


def test_patient_id_must_match_the_customer_reference() -> None:
    assert patient_id_matches_reference("HD-2231", "P-2231") is True
    assert patient_id_matches_reference("HD-3310", "P-3301") is False
