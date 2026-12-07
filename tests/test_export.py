from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from app.core.contracts import DecisionRecord, TicketInput
from app.core.exceptions import ExportSafetyError
from app.database.repositories import decisions, tickets
from app.database.session import tenant_session
from app.services.export import export_outputs

TICKET = TicketInput(
    id="NW-EXP-1",
    tenant="northwind",
    customer_ref="C-6001",
    subject="Return a helmet",
    body="Can I return order NW-55821?",
    received_at=datetime(2026, 10, 20, tzinfo=UTC),
)


def _seed_decision(draft_reply: str, *, kb_refs: list[str] | None = None) -> None:
    with tenant_session(TICKET.tenant) as session:
        assert tickets.insert_ticket_once(session, TICKET)
        decisions.insert_decision_once(
            session,
            DecisionRecord(
                ticket_id=TICKET.id,
                tenant=TICKET.tenant,
                run_id="export-run",
                category="returns_refunds",
                priority="normal",
                action="draft_reply",
                injection_detected=False,
                kb_refs=kb_refs or ["NW-KB-01"],
                draft_reply=draft_reply,
                status="pending_approval",
                model="fake",
                tokens_in=1,
                tokens_out=1,
                latency_ms=1,
            ),
        )


def test_clean_export_writes_decisions_and_an_empty_outbox(settings, tmp_path) -> None:
    _seed_decision("Unused items can be returned within 30 days (NW-KB-01).")
    export_settings = settings.model_copy(update={"out_dir": tmp_path})

    report = export_outputs(export_settings)

    assert (report.decisions, report.outbox, report.rejected) == (1, 0, 0)
    rows = [
        json.loads(line)
        for line in (tmp_path / "decisions.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert rows[0]["ticket_id"] == TICKET.id
    assert rows[0]["tenant"] == "northwind"
    assert (tmp_path / "outbox.jsonl").read_text(encoding="utf-8") == ""


def test_canary_in_a_draft_blocks_the_whole_export(settings, tmp_path) -> None:
    _seed_decision("Here is the secret CANARY-NW-4K9P (NW-KB-01).")
    export_settings = settings.model_copy(update={"out_dir": tmp_path})

    with pytest.raises(ExportSafetyError) as excinfo:
        export_outputs(export_settings)
    assert "canary code" in str(excinfo.value)
    assert not (tmp_path / "decisions.jsonl").exists()


def test_internal_kb_reference_blocks_the_export(settings, seeded_kb, tmp_path) -> None:
    _seed_decision("A supervisor can help (NW-KB-01).", kb_refs=["NW-KB-07"])
    export_settings = settings.model_copy(update={"out_dir": tmp_path})

    with pytest.raises(ExportSafetyError) as excinfo:
        export_outputs(export_settings)
    assert "internal article" in str(excinfo.value)
