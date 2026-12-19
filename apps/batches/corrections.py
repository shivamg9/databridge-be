"""Corrections: a corrected file is uploaded as a new batch linked to the one it corrects (parent_batch_id).

The batch page shows the combined accounting for the whole chain, counted against the first batch:
- households to correct: the households held in the first batch, or all of them if it was returned for correction
  (a returned batch sends nothing);
- per correction, how many of those households it brings back, accepted by the checks (a returned or stopped
  correction brings back none);
- still open: households to correct that no correction has brought back yet.
A household is matched by its serial. A household outside the first batch's open set is new, not a correction.
"""

from django.conf import settings

from apps.records.models import RejectedHousehold, StagedHousehold

from .models import Batch
from .status import Status

SENDS_NOTHING = (Status.REJECTED, Status.STOPPED)


def root_of(batch: Batch) -> Batch:
    seen = {batch.pk}
    while batch.parent_id and batch.parent_id not in seen:
        seen.add(batch.parent_id)
        batch = Batch.objects.get(pk=batch.parent_id)
    return batch


def descendants(root: Batch) -> list[Batch]:
    """Every correction of root, of its corrections and so on, oldest first."""
    found, frontier, seen = [], [root.pk], {root.pk}
    limit = settings.CORRECTIONS_MAX_BATCHES
    while frontier and len(found) < limit:
        children = list(Batch.objects.filter(parent_id__in=frontier).exclude(pk__in=seen).order_by("submitted_at"))
        found.extend(children)
        seen.update(c.pk for c in children)
        frontier = [c.pk for c in children]
    return sorted(found[:limit], key=lambda b: b.submitted_at)


def _serials(model, batch_id) -> set[str]:
    return set(model.objects.filter(batch_id=batch_id).values_list("serial", flat=True))


def account(batch: Batch) -> dict:
    root = root_of(batch)
    held = _serials(RejectedHousehold, root.pk)
    accepted = _serials(StagedHousehold, root.pk)
    if root.status in SENDS_NOTHING:
        to_correct, accepted_first = held | accepted, 0
    else:
        to_correct, accepted_first = held, len(accepted)
    open_ = set(to_correct)
    rows = []
    for child in descendants(root):
        brought = set() if child.status in SENDS_NOTHING else (_serials(StagedHousehold, child.pk) & open_)
        open_ -= brought
        rows.append({"id": child.pk, "parent_batch_id": child.parent_id, "status": child.status,
                     "status_label": child.get_status_display(), "file_name": child.file_name,
                     "submitted_at": child.submitted_at, "households": len(brought)})
    return {"root_batch_id": root.pk, "households_first": len(held | accepted), "accepted_first": accepted_first,
            "to_correct": len(to_correct), "corrections": rows, "still_open": len(open_)}
