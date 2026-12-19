"""What the approver sees of a batch: counts, reject reasons, the file, and a masked sample of people.

The sample spreads `approver_sample_size` staged people evenly over the batch, so a large batch is not judged by its
first rows. Values are masked with the mapping's `masking` rules: the fields listed in `last4` show only their last
4 characters (NIN, phone, account number, BVN), other personal (pii) fields show their first character or, for a
date, its year, and sensitive personal fields are left out. Masking happens here, so the console never receives
the full values.
"""

from apps.accounts.roles import Perm, permissions_for
from apps.records.models import StagedMember
from apps.settings.service import get_setting

from .models import Batch
from .report import reject_reasons

# Shown on the batch page, but on the approval page they repeat what the other reasons already say.
APPROVER_HIDDEN_RULES = frozenset({"HOUSEHOLD_HELD"})


class Masker:
    def __init__(self, config: dict):
        masking = config.get("masking") or {}
        self.last4 = set(masking.get("last4") or [])
        self.min_hidden = int(masking.get("min_hidden", 3))
        self.fields = {f["name"]: f for f in config.get("fields", []) if f.get("name")}

    def value(self, name: str, v):
        if v is None or v == "" or v == []:
            return v
        f = self.fields.get(name, {})
        if name in self.last4:
            s = str(v)
            return "*" * max(len(s) - 4, self.min_hidden) + s[-4:]
        if not f.get("pii"):
            return v
        if isinstance(v, (int, float, bool)) or f.get("type") in ("decimal", "integer", "boolean"):
            return None
        if f.get("type") == "date":
            return f"{str(v)[:4]}-**-**"
        s = str(v)
        return s[:1] + "*" * max(len(s) - 1, self.min_hidden)

    def record(self, record: dict) -> dict:
        out = {}
        for name, v in record.items():
            f = self.fields.get(name, {})
            if f.get("sensitive_personal"):
                continue
            masked = self.value(name, v)
            if masked is not None or v is None:
                out[name] = masked
        return out

    def columns(self, record_keys: set[str]) -> list[dict]:
        """Columns in mapping order, only those present in the sample."""
        return [{"name": n, "label": f.get("label") or n} for n, f in self.fields.items()
                if n in record_keys and not f.get("sensitive_personal")]


def spread(total: int, n: int) -> list[int]:
    """n positions spread evenly over 0..total-1 (all of them when total <= n)."""
    if total <= 0 or n <= 0:
        return []
    if total <= n:
        return list(range(total))
    return sorted({(k * total) // n for k in range(n)})


def sample(batch: Batch, n: int) -> tuple[list[dict], list[dict]]:
    config = batch.mapping.config if batch.mapping_id else {}
    masker = Masker(config or {})
    members = StagedMember.objects.filter(batch_id=batch.pk).order_by("row_no")
    rows = []
    for pos in spread(members.count(), n):
        m = members.values("row_no", "serial", "record")[pos]
        rows.append({"row_no": m["row_no"], "household": m["serial"], "values": masker.record(m["record"] or {})})
    keys = set().union(*(r["values"].keys() for r in rows)) if rows else set()
    return masker.columns(keys), rows


def approver_view(batch: Batch, user) -> dict:
    columns, rows = sample(batch, int(get_setting("approver_sample_size")))
    transform = (batch.stage_counts or {}).get("transform") or {}
    is_uploader = batch.submitted_by_id is not None and batch.submitted_by_id == user.pk
    return {
        "counts": transform,
        "reject_reasons": [r for r in reject_reasons(batch.pk) if r["rule"] not in APPROVER_HIDDEN_RULES],
        "sample_columns": columns,
        "sample": rows,
        "is_uploader": is_uploader,
        "can_decide": batch.status == "PENDING_APPROVAL" and not is_uploader and Perm.BATCH_APPROVE in permissions_for(user.role),
    }
