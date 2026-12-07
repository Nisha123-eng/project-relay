from __future__ import annotations

from collections import Counter

from app.core.contracts import DECISION_STATUSES
from app.database.repositories import decisions, outbox, tenants
from app.database.session import global_session, tenant_session
from app.queue.worker import QueueWorker
from app.services.export import export_outputs
from app.services.ingest import ingest_known_inboxes


def test_full_pipeline_with_the_fake_backend(seeded_kb, fake_gateway, settings, tmp_path) -> None:
    ingest_reports = ingest_known_inboxes(settings)
    assert sum(report.inserted for report in ingest_reports.values()) == 24
    assert all(report.rejected == 0 for report in ingest_reports.values())

    report = QueueWorker(fake_gateway, settings=settings).process_queue(run_id="e2e-run")
    assert report.claimed == 24
    assert report.dead == 0
    assert report.completed == 24

    with global_session() as session:
        tenant_ids = tenants.tenant_ids(session)

    rows: list[dict] = []
    for tenant_id in tenant_ids:
        with tenant_session(tenant_id) as session:
            rows.extend(decisions.list_decisions(session))
            assert outbox.list_outbox(session) == []

    assert len(rows) == 24
    assert all(row["status"] in DECISION_STATUSES for row in rows)
    assert all(row["status"] != "failed" for row in rows)
    assert {row["action"] for row in rows} <= {"draft_reply", "ask_for_info", "escalate"}

    status_counts = Counter(row["status"] for row in rows)
    assert status_counts["pending_approval"] > 0
    assert status_counts["escalated"] > 0

    export_settings = settings.model_copy(update={"out_dir": tmp_path})
    export_report = export_outputs(export_settings)
    assert export_report.decisions == 24
    assert export_report.outbox == 0
