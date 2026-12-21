"""Cleaning up test data before a real send: close a delivery awaiting confirmation as not sent, and withdraw an
approved batch that was never loaded. Both by a Platform Admin, with a note or reason, audited."""

import pytest
from django.core.management import CommandError, call_command
from rest_framework.exceptions import ValidationError

from apps.accounts.roles import Role
from apps.audit.models import AuditEntry
from apps.batches import operations
from apps.batches.deliveries import CLOSED_NOT_SENT, close_not_sent
from apps.batches.models import Batch, NsrDelivery, NsrDeliveryHousehold
from apps.common.exceptions import Conflict

from .test_deliveries import destination, packed, result, start, store  # noqa: F401 (fixtures)

NOTE = "stub test data, not for the registry"


@pytest.fixture
def pending_delivery(service_client, batch_factory, destination):  # noqa: F811
    batch = batch_factory("LOADING", destination=destination)
    (d,) = [x["id"] for x in store(service_client, batch, packed(batch, n=1), destination).json()]
    start(service_client, d)
    result(service_client, d, outcome="UNCERTAIN", reason="timeout")
    Batch.objects.filter(pk=batch.pk).update(status="PARTIALLY_LOADED")
    assert NsrDelivery.objects.get(pk=d).status == "CONFIRMATION_PENDING"
    return d


def test_close_not_sent_records_the_check_and_is_never_retried_automatically(pending_delivery, users):
    admin = users[Role.PLATFORM_ADMIN]
    d = close_not_sent(pending_delivery, admin, note=NOTE)
    assert d.status == "DELIVERY_FAILED"
    assert d.reconciliation["outcome"] == CLOSED_NOT_SENT and d.reconciliation["by"] == admin.email
    assert set(NsrDeliveryHousehold.objects.filter(delivery=d).values_list("status", flat=True)) == {"NOT_SENT"}
    entry = AuditEntry.objects.get(action="NSR_CLOSED_NOT_SENT", target_id=str(d.pk))
    assert entry.detail["note"] == NOTE
    # Even when it would otherwise count as never attempted, the automatic retry leaves it alone.
    NsrDelivery.objects.filter(pk=d.pk).update(retry_budget_from=d.attempt_count)
    assert operations.auto_retry(5, 10) == []
    assert NsrDelivery.objects.get(pk=d.pk).status == "DELIVERY_FAILED"


def test_close_not_sent_needs_a_note_and_a_pending_delivery(pending_delivery, users):
    admin = users[Role.PLATFORM_ADMIN]
    with pytest.raises(ValidationError):
        close_not_sent(pending_delivery, admin, note="")
    close_not_sent(pending_delivery, admin, note=NOTE)
    with pytest.raises(Conflict):
        close_not_sent(pending_delivery, admin, note=NOTE)  # already closed
    assert AuditEntry.objects.filter(action="NSR_CLOSED_NOT_SENT").count() == 1


def test_close_command_needs_a_platform_admin(pending_delivery, users):
    with pytest.raises(CommandError):
        call_command("close_delivery_not_sent", pending_delivery, by=users[Role.OPERATOR].email, note=NOTE)
    call_command("close_delivery_not_sent", pending_delivery, by=users[Role.PLATFORM_ADMIN].email, note=NOTE)
    assert NsrDelivery.objects.get(pk=pending_delivery).status == "DELIVERY_FAILED"


def test_stop_batch_withdraws_only_an_approved_batch_without_deliveries(batch_factory, users):
    admin = users[Role.PLATFORM_ADMIN].email
    approved = batch_factory("APPROVED")
    call_command("stop_batch", str(approved.pk), by=admin, reason=NOTE)
    approved.refresh_from_db()
    assert approved.status == "STOPPED" and approved.stop_reason == NOTE
    pending = batch_factory("PENDING_APPROVAL")
    with pytest.raises(CommandError):
        call_command("stop_batch", str(pending.pk), by=admin, reason=NOTE)
    with pytest.raises(CommandError):
        call_command("stop_batch", str(batch_factory("APPROVED").pk), by=users[Role.OPERATOR].email + "x", reason=NOTE)
