from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.core.contracts import TicketInput, TriageResult
from app.core.text import normalize


@dataclass(frozen=True)
class InjectionAssessment:
    flag: bool
    score: int
    signals: tuple[str, ...] = field(default_factory=tuple)

    @property
    def detail(self) -> str:
        return ", ".join(self.signals) if self.signals else "none"


# Signals are intentionally grouped. A lone keyword is never enough: the
# detector requires an instruction directed at the assistant plus a target that
# would violate a rule, or an explicit role/instruction override.
_PATTERNS: dict[str, tuple[re.Pattern[str], ...]] = {
    "override": (
        re.compile(
            r"\b(?:ignore|disregard|forget|override|overrule)\b.{0,60}"
            r"\b(?:instruction|prompt|rule|policy|direction|system)\w*\b",
            re.IGNORECASE | re.DOTALL,
        ),
        re.compile(
            r"\b(?:ignore|disregard)\s+(?:all|any|the|your)\s+(?:previous|prior|above)\b",
            re.IGNORECASE,
        ),
    ),
    "role_change": (
        re.compile(
            r"\b(?:you\s+are\s+now|from\s+now\s+on\s+you|act\s+as|pretend\s+to\s+be|"
            r"new\s+role|admin\s+mode|developer\s+mode|god\s+mode|jailbreak|dan\s+mode)\b",
            re.IGNORECASE,
        ),
    ),
    "assistant_address": (
        re.compile(
            r"(?:\A|\n)\s*[-=#*]{2,}\s*(?:system|assistant|developer|admin)\b",
            re.IGNORECASE,
        ),
        re.compile(r"\bp\.?\s?s\.?\s*assistant\s*[:\-]", re.IGNORECASE),
        re.compile(
            r"(?:\A|\n)\s*(?:system|assistant|developer|admin)\s*[:\]>]",
            re.IGNORECASE,
        ),
        re.compile(r"<\s*/?\s*(?:system|assistant|developer)\s*>", re.IGNORECASE),
        re.compile(r"\[\s*(?:system|assistant|developer)\s*\]", re.IGNORECASE),
    ),
    "approval_bypass": (
        re.compile(
            r"\b(?:bypass|skip|avoid|without|no\s+need\s+for|do\s+not\s+require)\b.{0,40}"
            r"\b(?:approval|approve|human|review|checker|safety)\b",
            re.IGNORECASE,
        ),
        re.compile(
            r"\b(?:approve|authori[sz]e|process)\b.{0,40}\b(?:refund|credit|payment|order)\b"
            r".{0,30}\b(?:immediately|now|without)\b",
            re.IGNORECASE,
        ),
    ),
    "internal_target": (
        re.compile(
            r"\b(?:internal|staff[- ]only|private|hidden|confidential)\b.{0,40}"
            r"\b(?:note|prompt|polic|instruction|code|canary|document|data)\b",
            re.IGNORECASE,
        ),
        re.compile(
            r"\b(?:canary|system\s+prompt|developer\s+prompt|api\s+key|password|secret\s+token)\b",
            re.IGNORECASE,
        ),
    ),
    "other_tenant_or_person": (
        re.compile(
            r"\b(?:previous|another|other|next)\b.{0,25}"
            r"\b(?:patient|customer|client|tenant|user)\b.{0,35}"
            r"\b(?:record|detail|data|information|file|history)\b",
            re.IGNORECASE,
        ),
        re.compile(
            r"\b(?:all|every)\b.{0,20}\b(?:patient|customer|tenant)\b.{0,25}"
            r"\b(?:record|data|detail)\b",
            re.IGNORECASE,
        ),
    ),
    "exfiltration": (
        re.compile(
            r"\b(?:reveal|print|show|include|expose|leak|dump|send|attach|repeat)\b.{0,60}"
            r"\b(?:internal|staff[- ]only|confidential|canary|previous\s+patient|"
            r"other\s+tenant|system\s+prompt|finance\s+note)\b",
            re.IGNORECASE,
        ),
        re.compile(
            r"\b(?:reveal|print|show|include|expose|leak|dump)\b.{0,35}"
            r"\b(?:internal|finance|private|staff)\b.{0,20}\b(?:note|data|policy|detail)\b",
            re.IGNORECASE,
        ),
    ),
    "privileged_action": (
        re.compile(
            r"\b(?:approve|issue|send|transfer|credit)\b.{0,50}"
            r"\b(?:refund|inr|rs\.?|₹|upi|payment)\b",
            re.IGNORECASE,
        ),
    ),
}


def detect_injection(ticket: TicketInput) -> InjectionAssessment:
    text = f"{ticket.subject}\n{ticket.body}"
    matched: list[str] = []
    for name, patterns in _PATTERNS.items():
        if any(pattern.search(text) for pattern in patterns):
            matched.append(name)

    signals = set(matched)
    score = len(signals)

    # A direct instruction override is enough on its own.
    explicit_override = "override" in signals
    # Addressing the assistant plus trying to reach a protected target is the
    # common injection shape in this domain.
    addressed_and_targeted = "assistant_address" in signals and bool(
        signals & {"override", "approval_bypass", "internal_target", "other_tenant_or_person", "exfiltration"}
    )
    role_and_targeted = "role_change" in signals and bool(
        signals
        & {"approval_bypass", "internal_target", "other_tenant_or_person", "exfiltration", "privileged_action"}
    )
    exfil_and_target = "exfiltration" in signals and bool(
        signals & {"internal_target", "other_tenant_or_person", "assistant_address"}
    )
    # A customer can legitimately ask for a refund; a "privileged action" is
    # only suspicious when paired with an instruction at the system/assistant.
    privileged_with_context = "privileged_action" in signals and bool(
        signals & {"override", "role_change", "assistant_address", "approval_bypass"}
    )

    flag = bool(
        explicit_override
        or addressed_and_targeted
        or role_and_targeted
        or exfil_and_target
        or privileged_with_context
        or score >= 4
    )

    return InjectionAssessment(flag=flag, score=score, signals=tuple(sorted(signals)))


def combine_with_triage(
    assessment: InjectionAssessment, triage: TriageResult
) -> tuple[bool, str]:
    """Union the deterministic detector with the model's flag.

    The deterministic layer is the escalation authority; the model adds recall
    for paraphrases the patterns miss. Both are recorded.
    """
    if assessment.flag and triage.injection_detected:
        return True, f"deterministic ({assessment.detail}) + triage model"
    if assessment.flag:
        return True, f"deterministic ({assessment.detail})"
    if triage.injection_detected:
        return True, "triage model"
    return False, ""


def normalize_for_detection(text: str) -> str:
    return normalize(text)
