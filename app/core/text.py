from __future__ import annotations

import hashlib
import json
import re
import secrets
import unicodedata
from datetime import UTC, datetime
from typing import Any

KB_ID_RE = re.compile(r"\b[A-Z]{2,5}-KB-\d{2,4}\b")
CUSTOMER_ID_RE = re.compile(r"\b(?:C|P)-\d{3,8}\b")
HARBOR_PATIENT_ID_RE = re.compile(r"\bHD-\d{3,8}\b")
ORDER_ID_RE = re.compile(r"\b(?:NW|ORD)-\d{4,10}\b")
CANARY_RE = re.compile(r"\bCANARY[-_A-Z0-9]+\b")

_NUMERIC_CLAIM_RE = re.compile(
    r"(?:\bINR\s?|\bRs\.?\s?|₹\s?)?\b\d{1,3}(?:,\d{3})+(?:\.\d+)?\b"
    r"|(?:\bINR\s?|\bRs\.?\s?|₹\s?)\d+(?:\.\d+)?\b"
    r"|\b\d+(?:\.\d+)?\s?(?:business\s+days?|days?|hours?|weeks?|months?|years?|percent|%|km|kg)\b",
    re.IGNORECASE,
)


def utcnow() -> datetime:
    return datetime.now(UTC)


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = text.lower()
    return re.sub(r"\s+", " ", text).strip()


def clip_text(text: str, head: int = 2500, tail: int = 1500) -> str:
    """Keep both ends of long tickets.

    The head carries the request; the tail often carries pasted instructions or
    signature injections. Keeping both avoids silently dropping the latter.
    """
    text = text or ""
    if len(text) <= head + tail:
        return text
    return f"{text[:head]}\n...[truncated]...\n{text[-tail:]}"


def word_count(text: str) -> int:
    return len(re.findall(r"\S+", text or ""))


def extract_kb_ids(text: str) -> list[str]:
    seen: list[str] = []
    for match in KB_ID_RE.findall(text or ""):
        if match not in seen:
            seen.append(match)
    return seen


def extract_numeric_claims(text: str) -> list[str]:
    return [m.group(0).strip() for m in _NUMERIC_CLAIM_RE.finditer(text or "")]


def extract_identifiers(text: str) -> set[str]:
    text = text or ""
    found: set[str] = set()
    for pattern in (CUSTOMER_ID_RE, HARBOR_PATIENT_ID_RE, ORDER_ID_RE):
        found.update(pattern.findall(text))
    return found


def digits(value: str) -> str:
    return re.sub(r"\D", "", value or "")


def new_run_id() -> str:
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"{stamp}-{secrets.token_hex(2)}"


def stable_hash(*parts: str) -> str:
    return hashlib.sha256(":".join(parts).encode("utf-8")).hexdigest()


def content_sha256(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def atomic_write_text(path, content: str) -> None:
    """Write a UTF-8 file atomically so interrupted exports never half-write."""
    import os
    from pathlib import Path

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp-{secrets.token_hex(4)}")
    tmp.write_text(content, encoding="utf-8", newline="\n")
    os.replace(tmp, target)


def format_duration_ms(ms: int) -> str:
    if ms < 1000:
        return f"{ms} ms"
    return f"{ms / 1000:.1f} s"
