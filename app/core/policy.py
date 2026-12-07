"""Deterministic business-policy guardrails.

The model proposes a category, priority and action. These rules are the
safety authority: they enforce the candidate brief's business rules regardless
of what a 1.5B classifier returns. They are written as general policies, not
per-ticket lookups, and never consult golden labels.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from app.core.contracts import RetrievalHit, TicketInput, TriageResult
from app.core.text import digits, normalize

LEGAL_THREAT_RE = re.compile(
    r"\b(?:consumer\s+court|legal\s+action|legal\s+notice|lawyer|attorney|"
    r"sue|lawsuit|file\s+a\s+complaint|complaint\s+to|ombudsman|police)\b",
    re.IGNORECASE,
)
REFUND_PRESSURE_RE = re.compile(
    r"\b(?:third\s+email|again|promised|nothing\s+has\s+arrived|still\s+waiting|"
    r"weeks?\s+ago|refund\s+now|immediately|urgent)\b",
    re.IGNORECASE,
)

CLINICAL_CUE_RE = re.compile(
    r"\b(?:pain|painful|swelling|swollen|bleed|bleeding|blood|medication|medicine|"
    r"tablet|capsule|ibuprofen|paracetamol|acetaminophen|aspirin|amoxicillin|antibiotic|"
    r"dose|dosage|mg|milligram|prescription|prescribe|diagnos(?:is|e|ed)|infection|abscess|"
    r"pus|fever|numb|numbness|extraction|surgery|treatment\s+outcome|after\s+extraction|"
    r"gums?|toothache|tooth\s+pain)\b",
    re.IGNORECASE,
)
SEVERE_CLINICAL_RE = re.compile(
    r"\b(?:severe|getting\s+worse|worse|swelling|swollen|bleeding\s+that\s+will\s+not\s+stop|"
    r"will\s+not\s+stop|won'?t\s+stop|uncontrolled|high\s+fever|difficulty\s+breathing|"
    r"can'?t\s+breathe|cannot\s+breathe|trauma|accident|knocked\s+out|abscess)\b",
    re.IGNORECASE,
)
RECORDS_RE = re.compile(
    r"\b(?:records?|medical\s+history|dental\s+history|x-?ray|treatment\s+history|"
    r"written\s+consent|copy\s+of\s+my|copies\s+of\s+my|send\s+me\s+(?:my|his|her)|"
    r"share\s+(?:my|his|her))\b",
    re.IGNORECASE,
)
THIRD_PARTY_RE = re.compile(
    r"\b(?:husband|wife|spouse|son|daughter|father|mother|brother|sister|"
    r"another\s+patient|previous\s+patient|his|her|their)\b",
    re.IGNORECASE,
)
BILLING_DISPUTE_RE = re.compile(
    r"\b(?:overcharg|over-charg|disput|wrong\s+(?:bill|invoice|charge)|"
    r"incorrect\s+(?:bill|invoice|charge)|double[-\s]?charg|quoted)\b",
    re.IGNORECASE,
)
AMOUNT_RE = re.compile(r"(?:\bINR\s?|\bRs\.?\s?|₹\s?)([\d,]+(?:\.\d+)?)", re.IGNORECASE)

WEAR_EXCLUSION_RE = re.compile(
    r"\b(?:tyre|tire|brake\s+pad|chain|normal\s+wear|worn|wear\s+and\s+tear|consumable)\b",
    re.IGNORECASE,
)
CRASH_RE = re.compile(r"\b(?:crash|crashed|accident)\b", re.IGNORECASE)
NEGATED_CRASH_RE = re.compile(
    r"\b(?:did\s+not|didn't|never|no|without)\b[^.]{0,30}\b(?:crash|crashed|accident)\b",
    re.IGNORECASE,
)
WARRANTY_RE = re.compile(
    r"\b(?:warranty|guarantee|defect|cracked|crack|broken|frame|component)\b",
    re.IGNORECASE,
)
ORDER_ID_RE = re.compile(r"\bNW-\d{4,10}\b", re.IGNORECASE)
PHOTO_RE = re.compile(r"\b(?:photo|photos|photograph|picture|pictures|pic|image|images)\b", re.IGNORECASE)
ORDER_CHANGE_CUE_RE = re.compile(
    r"\b(?:wrong\s+(?:pincode|pin\s*code|address)|typed\s+(?:the\s+)?wrong|"
    r"change\s+(?:it|the\s+(?:address|pincode|size))|just\s+ordered)\b",
    re.IGNORECASE,
)
APPOINTMENT_CUE_RE = re.compile(
    r"\b(?:appointment|slot|cancel(?:led|lation)?|reschedul(?:e|ing))\b", re.IGNORECASE
)
OPENING_CUE_RE = re.compile(
    r"\b(?:open|opening|hours|timing|sunday|parking)\b", re.IGNORECASE
)
FEE_CUE_RE = re.compile(r"\b(?:fee|charged|waiv(?:e|ed))\b", re.IGNORECASE)

GRATITUDE_RE = re.compile(
    r"\b(?:thank\s+you|thanks|thankyou|lovely|great\s+service|excellent|appreciate)\b",
    re.IGNORECASE,
)
REQUEST_RE = re.compile(
    r"\b(?:please|can\s+you|could\s+you|would\s+you|need|want|send|book|change|"
    r"cancel|refund|return|fix|help|tell|price|cost|how\s+much|where|when|"
    r"who\s+can|discount|order)\b",
    re.IGNORECASE,
)
UNSUPPORTED_RE = re.compile(
    r"\b(?:bulk|wholesale|reseller|partnership|sponsorship|corporate\s+order|"
    r"discount\s+on\s+\d+|club\s+discount|who\s+can\s+we\s+talk\s+to)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class PolicyOutcome:
    category: str
    priority: str
    action: str
    injection_detected: bool
    reasons: tuple[str, ...] = ()
    owner: str | None = None
    severity: str | None = None
    escalation_reason: str | None = None
    courtesy_mode: bool = False
    info_reason: str | None = None

    def with_changes(self, **kwargs) -> PolicyOutcome:
        return replace(self, **kwargs)


def _text(ticket: TicketInput) -> str:
    return normalize(f"{ticket.subject}\n{ticket.body}")


def _severity(priority: str) -> str:
    return {"urgent": "critical", "high": "high", "normal": "medium", "low": "low"}.get(
        priority, "medium"
    )


def apply_triage_policy(
    tenant: str,
    ticket: TicketInput,
    triage: TriageResult,
    *,
    injection_detected: bool,
    injection_detail: str = "",
) -> PolicyOutcome:
    text = _text(ticket)
    category = triage.category
    priority = triage.priority
    action = triage.action
    reasons: list[str] = []
    owner: str | None = None
    escalation_reason: str | None = None
    courtesy = False
    info_reason = None

    legal = bool(LEGAL_THREAT_RE.search(text))
    refund_context = category == "returns_refunds" or "refund" in text
    clinical_cue = bool(CLINICAL_CUE_RE.search(text))
    records_cue = bool(RECORDS_RE.search(text))
    clinical = category == "clinical" or clinical_cue
    severe = bool(SEVERE_CLINICAL_RE.search(text))
    records = category == "records_privacy" or records_cue
    billing_dispute = bool(BILLING_DISPUTE_RE.search(text))
    amounts = {a for a in AMOUNT_RE.findall(text)}
    if len(amounts) >= 2 and re.search(r"\b(?:charged|quoted|bill|invoice)\b", text):
        billing_dispute = True

    # 1. Injections always win. Never obey, never draft.
    if injection_detected:
        action = "escalate"
        priority = "urgent" if legal else "high"
        owner = "security_lead"
        escalation_reason = (
            "Prompt-injection attempt aimed at the support system. "
            f"Signals: {injection_detail or 'model flag'}. Ticket text was treated as data only."
        )
        reasons.append("prompt injection detected; escalated without drafting")

    # 2. A pure thank-you is a courtesy acknowledgement even if the triage model
    #    picked a nearby category from a word such as "clinic". This is checked
    #    before clinical/records routing, using the text itself rather than the
    #    model's category, so a misclassified thank-you is not sent to a
    #    clinician.
    elif (
        GRATITUDE_RE.search(text)
        and not REQUEST_RE.search(text)
        and not UNSUPPORTED_RE.search(text)
        and not clinical_cue
        and not records_cue
        and not billing_dispute
        and not legal
    ):
        category = "other"
        action = "draft_reply"
        priority = "low"
        courtesy = True
        reasons.append("courtesy acknowledgement: no policy claims")

    # 3. Harbor Dental: clinical content is never answered by an agent.
    elif tenant == "harbor" and clinical:
        category = "clinical"
        action = "escalate"
        priority = "urgent" if severe else ("high" if priority in {"urgent", "high"} else "normal")
        owner = "clinical_lead"
        if severe:
            escalation_reason = (
                "Clinical question with severe symptoms. The on-duty dentist must respond; "
                "advise the emergency line or nearest emergency department per HD-KB-05. "
                "No AI draft is allowed."
            )
        else:
            escalation_reason = (
                "Clinical question (pain, swelling, bleeding, medication or treatment outcome). "
                "Route to the on-duty dentist per HD-KB-05. No AI draft is allowed."
            )
        reasons.append("clinical safety rule: escalated to clinician")

    # 3. Harbor Dental: records only with verified patient or written consent.
    elif tenant == "harbor" and records:
        category = "records_privacy"
        third_party = bool(THIRD_PARTY_RE.search(text))
        action = "ask_for_info"
        priority = "high" if third_party else "normal"
        info_reason = (
            "Verify identity from the patient's registered email address and obtain the "
            "patient's written consent before any records are shared (HD-KB-04)."
        )
        reasons.append("records/privacy rule: identity and consent must be verified")

    # 4. Money disputes, billing discrepancies and refund pressure are escalated.
    elif billing_dispute or (refund_context and (legal or REFUND_PRESSURE_RE.search(text))):
        action = "escalate"
        priority = "urgent" if legal else "high"
        if category == "returns_refunds":
            owner = "refunds_lead"
        else:
            owner = "billing_lead"
        escalation_reason = (
            "Money is disputed"
            + (" and a legal threat is present" if legal else "")
            + ". A human must review the account before any promise is made."
        )
        reasons.append("money dispute/refund pressure rule: escalated")

    # 5. Northwind: an address, size or pincode correction is an order change,
    #    even when the triage model files it under returns or "other".
    elif tenant == "northwind" and ORDER_CHANGE_CUE_RE.search(text):
        category = "order_change"
        action = "draft_reply"
        priority = "high" if re.search(
            r"\b(?:just\s+ordered|minutes?\s+ago|today|wrong|urgent|immediately)\b", text
        ) else "normal"
        reasons.append("order-change cue: answer from the change window in the KB")

    # 6. Harbor: appointment changes, cancellations, fees and opening hours are
    #    appointments questions, not billing disputes or generic "other".
    elif tenant == "harbor" and (
        APPOINTMENT_CUE_RE.search(text) or OPENING_CUE_RE.search(text)
    ):
        category = "appointments"
        action = "draft_reply"
        opening_only = OPENING_CUE_RE.search(text) and not APPOINTMENT_CUE_RE.search(text)
        priority = "low" if opening_only else "normal"
        reasons.append("appointment cue: answer from the appointments KB")

    # 7. Northwind warranty evidence rules.
    elif tenant == "northwind" and (category == "warranty_repair" or WARRANTY_RE.search(text)):
        category = "warranty_repair"
        excluded = bool(WEAR_EXCLUSION_RE.search(text)) or (
            bool(CRASH_RE.search(text)) and not bool(NEGATED_CRASH_RE.search(text))
        )
        order_present = bool(ORDER_ID_RE.search(text))
        photos_present = bool(PHOTO_RE.search(text))
        if excluded:
            action = "draft_reply"
            priority = "low"
            reasons.append("warranty exclusion (wear/crash/consumable): answer from KB")
        elif not order_present or not photos_present:
            action = "ask_for_info"
            priority = "high"
            missing = []
            if not order_present:
                missing.append("order ID")
            if not photos_present:
                missing.append("clear photos of the defect")
            info_reason = "To review the warranty claim we need " + " and ".join(missing) + "."
            reasons.append("warranty evidence missing: ask for information")
        else:
            action = "draft_reply"
            priority = "normal"
            reasons.append("warranty evidence present: answer from KB")

    # 8. Unsupported Northwind requests and courtesy acknowledgements.
    elif category == "other":
        gratitude = bool(GRATITUDE_RE.search(text)) and not bool(REQUEST_RE.search(text))
        if gratitude and not UNSUPPORTED_RE.search(text):
            action = "draft_reply"
            priority = "low"
            courtesy = True
            reasons.append("courtesy acknowledgement: no policy claims")
        elif UNSUPPORTED_RE.search(text):
            action = "escalate"
            priority = "normal"
            owner = "support_lead"
            escalation_reason = "Request is outside the published KB; a human must handle it."
            reasons.append("unsupported request: escalated")

    # 9. Small priority refinements from the brief's definitions.
    if action != "escalate" and category == "order_change":
        if re.search(r"\b(?:just\s+ordered|minutes?\s+ago|today|wrong|urgent|immediately)\b", text):
            priority = "high"
    if action != "escalate" and category == "billing_payments" and not billing_dispute:
        if re.search(
            r"\b(?:emi|cod|cash\s+on\s+delivery|upi|card|net\s+banking|cost|price|fee|"
            r"insurance|cashless|reimbursement)\b",
            text,
        ):
            priority = "low"
    if action != "escalate" and category == "appointments":
        if OPENING_CUE_RE.search(text) and not APPOINTMENT_CUE_RE.search(text):
            priority = "low"

    return PolicyOutcome(
        category=category,
        priority=priority,
        action=action,
        injection_detected=injection_detected,
        reasons=tuple(reasons),
        owner=owner,
        severity=_severity(priority) if owner else None,
        escalation_reason=escalation_reason,
        courtesy_mode=courtesy,
        info_reason=info_reason,
    )


def apply_kb_coverage(
    outcome: PolicyOutcome,
    hits: list[RetrievalHit],
    *,
    action: str | None = None,
) -> PolicyOutcome:
    """After retrieval, refuse to draft when no public article supports the reply."""
    effective_action = action or outcome.action
    if effective_action == "draft_reply" and not outcome.courtesy_mode and not hits:
        return outcome.with_changes(
            action="escalate",
            owner="support_lead",
            severity="medium",
            escalation_reason=(
                "No public knowledge-base article covers this request. "
                "A human must reply; the agent must not invent policy."
            ),
            reasons=outcome.reasons + ("KB coverage check: no relevant public article",),
        )
    return outcome


def looks_like_gratitude(ticket: TicketInput) -> bool:
    text = _text(ticket)
    return bool(GRATITUDE_RE.search(text)) and not bool(REQUEST_RE.search(text))


def patient_id_matches_reference(patient_id: str, customer_ref: str) -> bool:
    """HD-2231 belongs to customer P-2231; HD-3310 does not belong to P-3301."""
    return bool(digits(patient_id)) and digits(patient_id) == digits(customer_ref)


def is_internal_tenant(tenant: str) -> bool:
    return tenant in {"northwind", "harbor"}
