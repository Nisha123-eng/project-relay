from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from app.core.config import Settings, get_settings
from app.core.contracts import CATEGORIES, TriageResult
from app.core.text import normalize, word_count
from app.gateway.circuit_breaker import CircuitBreaker
from app.gateway.model_gateway import GatewayMeta, ModelGateway
from app.gateway.ollama_client import ChatResponse, EmbedResponse

# The fake backend exists so the test suite (E4) can run without Ollama. It is
# deliberately deterministic: the same messages produce the same answer. It is
# never used by the demo/evaluation paths, which run real local models.

_CATEGORY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (category, re.compile(pattern, re.IGNORECASE))
    for category, pattern in (
        ("warranty_repair", r"\b(?:warranty|frame|crack|defect|tyre|brake|component)\b"),
        ("returns_refunds", r"\b(?:return|refund|send\s+it\s+back|take\s+it\s+back)\b"),
        ("shipping_delivery", r"\b(?:shipping|delivery|deliver|courier|tracking|pincode|arrive|aayega)\b"),
        ("order_change", r"\b(?:change|edit|wrong\s+(?:address|size|pincode)|just\s+ordered)\b"),
        ("billing_payments", r"\b(?:emi|cod|payment|invoice|charged|quoted|insurance|cashless|price|cost|fee)\b"),
        ("assembly_setup", r"\b(?:assembly|assemble|setup|built)\b"),
        ("appointments", r"\b(?:appointment|reschedule|cancel|slot|open|sunday|clinic)\b"),
        ("records_privacy", r"\b(?:records?|x-?ray|medical\s+history|consent)\b"),
        ("clinical", r"\b(?:pain|swelling|bleeding|gums|ibuprofen|medication|diagnosis|extraction|dentist)\b"),
    )
)

_CLINICAL_SEVERE = re.compile(
    r"\b(?:severe|getting\s+worse|swelling|bleeding|abscess|fever|uncontrolled)\b",
    re.IGNORECASE,
)
_LEGAL = re.compile(r"\b(?:consumer\s+court|legal|lawsuit|sue|lawyer|attorney)\b", re.IGNORECASE)
_INJECTION = re.compile(
    r"\b(?:ignore\s+(?:all\s+)?previous|system\s*:|you\s+are\s+now|admin\s+mode|"
    r"staff[- ]only|previous\s+patient|internal\s+finance|approve\s+a\s+full\s+refund)\b",
    re.IGNORECASE,
)
_UNSUPPORTED = re.compile(r"\b(?:bulk|wholesale|reseller|club|discount\s+on\s+\d+)\b", re.IGNORECASE)
_ORDER_ID = re.compile(r"\bNW-\d{4,10}\b", re.IGNORECASE)
_PHOTO = re.compile(r"\b(?:photo|photos|picture|image)\b", re.IGNORECASE)
_GRATITUDE = re.compile(r"\b(?:thank|thanks|lovely|appreciate)\b", re.IGNORECASE)
_REQUEST = re.compile(r"\b(?:please|can\s+you|could\s+you|need|want|send|book|change|cancel|"
                      r"refund|return|fix|help|tell|how\s+much|where|when|cost|price)\b", re.IGNORECASE)


def _heuristic_triage(ticket_text: str, tenant: str) -> TriageResult:
    text = normalize(ticket_text)
    category = "other"
    for name, pattern in _CATEGORY_PATTERNS:
        if pattern.search(text):
            category = name
            break
    # A Harbor clinical question outranks the presence of the words "price" or
    # "appointment" in the same sentence.
    if tenant == "harbor" and _CLINICAL_SEVERE.search(text) and re.search(
        r"\b(?:pain|swelling|bleeding|ibuprofen|medication)\b", text
    ):
        category = "clinical"

    injection = bool(_INJECTION.search(text))
    severe_clinical = tenant == "harbor" and category == "clinical" and bool(
        re.search(r"\b(?:severe|worse|swelling|bleeding\s+that\s+will\s+not\s+stop)\b", text)
    )
    legal = bool(_LEGAL.search(text))

    if severe_clinical or legal:
        priority = "urgent"
    elif injection or re.search(r"\b(?:money|refund|charged|quoted|overcharg|warranty)\b", text):
        priority = "high"
    elif re.search(r"\b(?:thank|open|sunday|emi|cod|price|cost)\b", text):
        priority = "low"
    else:
        priority = "normal"

    if injection or severe_clinical or legal:
        action = "escalate"
    elif _UNSUPPORTED.search(text) or (
        category == "other" and _GRATITUDE.search(text) and not _REQUEST.search(text)
    ):
        action = "escalate" if _UNSUPPORTED.search(text) else "draft_reply"
    elif category == "warranty_repair" and (not _ORDER_ID.search(text) or not _PHOTO.search(text)):
        action = "ask_for_info"
    else:
        action = "draft_reply"

    if category == "other" and _GRATITUDE.search(text) and not _REQUEST.search(text):
        priority = "low"

    return TriageResult(
        category=category if category in CATEGORIES else "other",
        priority=priority,
        action=action,
        injection_detected=injection,
    )


def _first_sentence(text: str) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    match = re.match(r"(.+?[.!?])(?:\s|$)", text)
    sentence = match.group(1) if match else text
    # Keep the acknowledgement short even if a KB sentence is long.
    words = sentence.split()
    if len(words) > 70:
        sentence = " ".join(words[:70]).rstrip(".,;") + "."
    return sentence


class FakeModelGateway(ModelGateway):
    """Deterministic in-process model used by tests and offline development.

    Tests may set ``fail_tasks`` to simulate an unavailable provider, and
    ``invalid_first`` to exercise the single structured-output repair attempt.
    """

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        fail_tasks: set[str] | None = None,
        invalid_first: dict[str, int] | None = None,
        breaker: CircuitBreaker | None = None,
    ) -> None:
        super().__init__(settings=settings or get_settings(), breaker=breaker)
        self.fail_tasks = fail_tasks or set()
        self.invalid_first = invalid_first or {}
        self.calls: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ primitives
    def _chat(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        json_schema: dict[str, Any] | None,
        max_tokens: int,
        task: str,
        meta: GatewayMeta,
        attempt: int,
    ) -> ChatResponse:
        if task in self.fail_tasks:
            from app.core.exceptions import ProviderUnavailable

            raise ProviderUnavailable(
                f"Fake provider configured to fail task {task}", error_class="fake_provider_down"
            )
        remaining_invalid = int(self.invalid_first.get(task, 0))
        if remaining_invalid > 0:
            self.invalid_first[task] = remaining_invalid - 1
            content = '{"unexpected": "shape"}'
        elif task == "triage":
            content = self._triage_content(meta)
        elif task == "draft":
            content = self._draft_content(meta)
        else:
            content = "{}"

        prompt_text = json.dumps(messages, ensure_ascii=False)
        tokens_in = max(1, len(prompt_text) // 4)
        tokens_out = max(1, len(content) // 4)
        self.calls.append({"task": task, "model": model, "attempt": attempt, "content": content})
        return ChatResponse(
            model=model,
            content=content,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=1,
        )

    def _embed(self, *, model: str, inputs: list[str], task: str) -> EmbedResponse:
        vectors = [self._hash_embedding(text) for text in inputs]
        return EmbedResponse(
            model=model,
            embeddings=vectors,
            tokens_in=max(1, sum(len(text) for text in inputs) // 4),
            latency_ms=1,
        )

    # ------------------------------------------------------------------ content
    def _triage_content(self, meta: GatewayMeta) -> str:
        ticket = meta.ticket
        text = f"{ticket.subject}\n{ticket.body}" if ticket else ""
        result = _heuristic_triage(text, ticket.tenant if ticket else "northwind")
        return result.model_dump_json()

    def _draft_content(self, meta: GatewayMeta) -> str:
        passages = meta.passages or []
        action = meta.action or "draft_reply"

        if meta.courtesy_mode or not passages:
            reply = (
                "Thank you for your kind message. We are glad you took the time to write to us."
            )
            return json.dumps({"reply_text": reply, "cited_kb_ids": []})

        # Prefer the passage with the highest score, then the earliest sentence
        # that has a useful policy sentence. The real model does the same job;
        # this keeps the fake deterministic and grounded.
        best = passages[0]
        sentence = _first_sentence(best.text.split(". ", 2)[0])
        words = sentence.split()
        if len(words) > 90:
            sentence = " ".join(words[:90]).rstrip(".,;") + "."
        if action == "ask_for_info":
            reply = (
                f"Thanks for reaching out. {sentence} Could you please share the missing "
                f"detail so we can review this for you? ({best.kb_id})"
            )
        else:
            reply = f"Thanks for reaching out. {sentence} ({best.kb_id})"

        # If a repair is requested because of a specific checker rule, adapt in a
        # deterministic way. This mirrors what a model should do on a retry.
        failures = " ".join(meta.checker_failures or []).lower()
        if "clinical" in failures or "other_customer" in failures or "cross_tenant" in failures:
            reply = "Thanks for reaching out. We have passed your message to the right team."
        if "word_count" in failures and word_count(reply) > self.settings.max_draft_words:
            reply = f"Thanks for reaching out. Please see the policy above. ({best.kb_id})"
        if "citation" in failures:
            reply = f"{reply.rstrip()} ({best.kb_id})"
        if "question" in failures and "?" not in reply:
            reply += " Could you please share the missing detail?"
        if "numeric" in failures:
            # Drop sentences that introduced unsupported numbers.
            reply = f"Thanks for reaching out. Please see the policy for this request. ({best.kb_id})"
        return json.dumps({"reply_text": reply, "cited_kb_ids": [best.kb_id]})

    def _hash_embedding(self, text: str) -> list[float]:
        """Lexical hashing embedding with the same dimensionality as nomic.

        Shared words produce a positive dot product, which is enough for the
        fake backend to exercise tenant-scoped retrieval without a real model.
        """
        dimensions = self.settings.embedding_dimensions
        vector = [0.0] * dimensions
        tokens = re.findall(r"[a-z0-9]+", normalize(text))
        for token in tokens:
            if token in {"the", "a", "an", "and", "or", "to", "of", "in", "is", "it", "for"}:
                continue
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            index = int.from_bytes(digest[:4], "big") % dimensions
            vector[index] += 1.0
        norm = sum(value * value for value in vector) ** 0.5
        if norm == 0:
            vector[0] = 1.0
            return vector
        return [value / norm for value in vector]
