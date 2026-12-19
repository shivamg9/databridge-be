"""Sample files for the console's Add Records page, built from a source's published mapping.

The rows are the synthetic people in the mapping's `samples` block; the columns are the template columns in order.
  template          the header row only
  valid             every row passes
  duplicates        one row repeated straight after itself (its household is held)
  schema-mismatch   a column missing and one renamed (the batch stops at landing)
  malicious         markup in a file named .xlsx (refused by the upload checks)
"""

from __future__ import annotations

import io

KINDS = {
    "template": "Template",
    "valid": "Valid",
    "duplicates": "Duplicates",
    "schema-mismatch": "Schema mismatch",
    "malicious": "Malicious",
}
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def template_columns(config: dict) -> list[str]:
    return [f["source_column"] for f in config.get("fields", []) if f.get("fill") == "source" and f.get("source_column")]


def _xlsx(columns: list[str], rows: list[dict]) -> bytes:
    from openpyxl import Workbook

    wb = Workbook(write_only=True)
    ws = wb.create_sheet("Records")
    ws.append(columns)
    for r in rows:
        ws.append([r.get(c, "") for c in columns])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build(config: dict, kind: str, source_code: str) -> tuple[str, bytes, str]:
    """(file name, bytes, content type)."""
    if kind not in KINDS:
        raise KeyError(kind)
    columns = template_columns(config)
    samples = config.get("samples") or {}
    rows = list(samples.get("rows") or [])
    name = f"{source_code}-{kind}.xlsx"
    if kind == "template":
        return f"{source_code}-template.xlsx", _xlsx(columns, []), XLSX
    if kind == "valid":
        return name, _xlsx(columns, rows), XLSX
    if kind == "duplicates":
        at = min(int(samples.get("duplicate_row", 1)), len(rows) - 1)
        return name, _xlsx(columns, rows[: at + 1] + [rows[at]] + rows[at + 1:]), XLSX
    if kind == "schema-mismatch":
        spec = samples.get("schema_mismatch") or {}
        drop, rename = set(spec.get("drop") or []), spec.get("rename") or {}
        cols = [rename.get(c, c) for c in columns if c not in drop]
        renamed = [{rename.get(k, k): v for k, v in r.items()} for r in rows]
        return name, _xlsx(cols, renamed), XLSX
    # malicious: an HTML page with a script, named as a spreadsheet
    return name, b"<html><script>alert('x')</script></html>", XLSX
