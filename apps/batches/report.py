"""What the batch page shows: the stage timeline, reject reasons grouped by rule, and the rejects workbook."""

from __future__ import annotations

import tempfile

from django.conf import settings
from django.db import connection

from apps.records.models import RejectedRow

from .models import Batch, BatchEvent
from .status import Status

# The ingest stages, in order. Each is reached when the batch first enters its status.
INGEST_STAGES = [
    (Status.RECEIVED, "Received", "File stored and checked"),
    (Status.LANDED, "Landed", "Rows stored as received"),
    (Status.TRANSFORMED, "Checked", "Rows checked, households built"),
    (Status.PENDING_APPROVAL, "Awaiting approval", "Waiting for a Platform Admin"),
]

RULE_LABELS = {
    "REQUIRED_FIELD_MISSING": "Required field missing",
    "FIELD_VALIDATION_FAILED": "Value fails a field rule",
    "MASKED_VALUE": "Masked value",
    "TRANSFORMATION_FAILED": "Value could not be converted",
    "DUPLICATE_IN_FILE": "Duplicate in this file",
    "HOUSEHOLD_HELD": "Another member of the household failed",
    "NO_HEAD": "Household has no head",
    "MULTIPLE_HEADS": "Household has more than one head",
    "CONSENT_NOT_GIVEN": "Consent not given",
    "CONSENT_MISSING": "Consent missing",
    "HOUSEHOLD_FIELD_CONFLICT": "Household members disagree",
    "TOO_MANY_MEMBERS": "Too many members",
}


def timeline(batch: Batch) -> list[dict]:
    """Each ingest stage: done, current (the batch waits here), running (being worked on), stopped or waiting."""
    reached = {}
    for e in BatchEvent.objects.filter(batch=batch, kind=BatchEvent.Kind.STATUS).order_by("at", "id"):
        reached.setdefault(e.to_status, e.at)
    reached.setdefault(Status.RECEIVED, batch.submitted_at)  # every batch starts there
    in_progress = batch.status in (Status.RECEIVED, Status.LANDED, Status.TRANSFORMED)
    out, next_marked = [], False
    for status, label, note in INGEST_STAGES:
        at = reached.get(status)
        if at is not None:
            state = "current" if status == batch.status == Status.PENDING_APPROVAL else "done"
        elif not next_marked:
            next_marked = True
            state = "stopped" if batch.status == Status.STOPPED else "running" if in_progress else "waiting"
        else:
            state = "waiting"
        out.append({"status": status, "label": label, "note": note, "state": state, "at": at})
    return out


def reject_reasons(batch_id) -> list[dict]:
    """Rows and households held, per rule, with one example reason."""
    with connection.cursor() as cur:
        cur.execute(
            """SELECT i->>'rule', count(*), count(DISTINCT r.serial), min(i->>'reason'), min(r.row_no)
                 FROM rejects.row r CROSS JOIN LATERAL jsonb_array_elements(r.issues) AS i
                WHERE r.batch_id = %s GROUP BY 1 ORDER BY 2 DESC, 1""",
            [str(batch_id)],
        )
        rows = cur.fetchall()
    return [{"rule": rule, "label": RULE_LABELS.get(rule, rule.replace("_", " ").capitalize()), "rows": n,
             "households": h, "example": ex, "first_row": first} for rule, n, h, ex, first in rows]


def template_columns(batch: Batch) -> list[str]:
    fields = ((batch.mapping.config if batch.mapping else {}) or {}).get("fields") or []
    return [f["source_column"] for f in fields if f.get("fill") == "source" and f.get("source_column")]


EXTRA_COLUMNS = ["Row in file", "Outcome", "Reason"]


def _text_cell(ws, value):
    from openpyxl.cell import WriteOnlyCell

    cell = WriteOnlyCell(ws, value=None)
    cell.value = value
    if isinstance(value, str):
        cell.data_type = "s"  # never a formula, whatever the text starts with
    return cell


def reasons_text(issues: list[dict]) -> str:
    return "; ".join(f"{i.get('field') or ''}: {i.get('reason') or i.get('rule')}".lstrip(": ") for i in issues or [])


def rejects_workbook(batch: Batch):
    """The held rows in the template layout (the mapping's source columns, in order), then row, outcome and reason.
    Written with openpyxl's write-only mode to a temporary file, so memory stays flat."""
    from openpyxl import Workbook

    columns = template_columns(batch)
    wb = Workbook(write_only=True)
    ws = wb.create_sheet("Rejects")
    ws.append(columns + EXTRA_COLUMNS)
    rows = RejectedRow.objects.filter(batch=batch).order_by("row_no").values_list("row_no", "outcome", "issues", "raw")
    for row_no, outcome, issues, raw in rows.iterator(chunk_size=settings.REJECTS_EXPORT_CHUNK_ROWS):
        raw = raw or {}
        cells = [_text_cell(ws, raw.get(c, "")) for c in columns]
        cells += [row_no, _text_cell(ws, outcome), _text_cell(ws, reasons_text(issues))]
        ws.append(cells)
    out = tempfile.SpooledTemporaryFile(max_size=settings.REJECTS_EXPORT_SPOOL_BYTES)
    wb.save(out)
    out.seek(0)
    return out
