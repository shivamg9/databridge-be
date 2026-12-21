import itertools

import pytest
from django.db import IntegrityError, transaction
from rest_framework.exceptions import NotFound, PermissionDenied

from apps.accounts.roles import Role
from apps.audit.models import AuditEntry
from apps.batches.models import Batch, BatchEvent
from apps.batches.status import ADMIN_ONLY, HUMAN_DECISIONS, TRANSITIONS, Actor, Status, is_allowed, transition
from apps.common.exceptions import Conflict

ALL = list(Status.values)
ALLOWED = [(a, b) for a, nexts in TRANSITIONS.items() for b in nexts]
REFUSED = [(a, b) for a, b in itertools.product(ALL, ALL) if a != b and not is_allowed(a, b)]
SERVICE = Actor(service="databridge-jobs", origin="jobs")


def test_table_covers_every_status_and_only_known_targets():
    assert set(TRANSITIONS) == set(ALL)
    for nexts in TRANSITIONS.values():
        assert set(nexts) <= set(ALL)


def test_terminal_statuses():
    assert TRANSITIONS[Status.RECONCILED] == frozenset()
    assert TRANSITIONS[Status.STOPPED] == frozenset()
    assert TRANSITIONS[Status.REJECTED] == frozenset()


def test_no_load_without_approval():
    # The only way into LOADING is from APPROVED, and APPROVED is reached only from PENDING_APPROVAL.
    assert [a for a, nexts in TRANSITIONS.items() if Status.LOADING in nexts] == [Status.APPROVED]
    assert [a for a, nexts in TRANSITIONS.items() if Status.APPROVED in nexts] == [Status.PENDING_APPROVAL]


@pytest.mark.parametrize(("current", "target"), ALLOWED)
def test_every_allowed_change_is_saved_with_event_and_audit(current, target, batch_factory, users):
    submitter = users[Role.OPERATOR]
    batch = batch_factory(current, submitted_by=submitter)
    actor = Actor(user=users[Role.PLATFORM_ADMIN]) if target in HUMAN_DECISIONS or (current, target) in ADMIN_ONLY else SERVICE

    result = transition(batch.pk, target, actor, reason="test reason")

    assert result.changed and result.from_status == current
    batch.refresh_from_db()
    assert batch.status == target
    event = BatchEvent.objects.get(batch=batch)
    assert (event.from_status, event.to_status, event.actor_label) == (current, target, actor.label)
    entry = AuditEntry.objects.get(action=f"BATCH_{target}", target_id=str(batch.pk))
    assert entry.actor_label == actor.label


@pytest.mark.parametrize(("current", "target"), REFUSED)
def test_every_other_change_is_refused_with_409(current, target, batch_factory):
    batch = batch_factory(current)
    with pytest.raises(Conflict) as err:
        transition(batch.pk, target, SERVICE)
    assert err.value.status_code == 409
    batch.refresh_from_db()
    assert batch.status == current
    assert not BatchEvent.objects.filter(batch=batch).exists()
    assert not AuditEntry.objects.filter(target_id=str(batch.pk)).exists()


def test_unknown_status_is_refused(batch_factory):
    batch = batch_factory()
    with pytest.raises(Conflict):
        transition(batch.pk, "DELIVERED", SERVICE)


def test_missing_batch_is_404(db):
    import uuid

    with pytest.raises(NotFound):
        transition(uuid.uuid4(), Status.LANDED, SERVICE)


def test_same_status_is_a_noop_so_retries_are_safe(batch_factory):
    batch = batch_factory(Status.LANDED)
    result = transition(batch.pk, Status.LANDED, SERVICE)
    assert result.changed is False
    assert not BatchEvent.objects.filter(batch=batch).exists()
    assert not AuditEntry.objects.filter(target_id=str(batch.pk)).exists()


def test_repeating_a_transition_twice_changes_once(batch_factory):
    batch = batch_factory(Status.RECEIVED)
    assert transition(batch.pk, Status.LANDED, SERVICE).changed
    assert not transition(batch.pk, Status.LANDED, SERVICE).changed
    assert BatchEvent.objects.filter(batch=batch).count() == 1


def test_jobs_engine_cannot_approve_or_reject(batch_factory, users):
    for target in HUMAN_DECISIONS:
        batch = batch_factory(Status.PENDING_APPROVAL, submitted_by=users[Role.OPERATOR])
        with pytest.raises(PermissionDenied):
            transition(batch.pk, target, SERVICE)
        batch.refresh_from_db()
        assert batch.status == Status.PENDING_APPROVAL


def test_maker_checker_submitter_cannot_decide(batch_factory, users):
    admin = users[Role.PLATFORM_ADMIN]
    batch = batch_factory(Status.PENDING_APPROVAL, submitted_by=admin)
    with pytest.raises(PermissionDenied) as err:
        transition(batch.pk, Status.APPROVED, Actor(user=admin))
    assert "Another person" in str(err.value.detail)
    batch.refresh_from_db()
    assert batch.status == Status.PENDING_APPROVAL and batch.decided_by is None


def test_maker_checker_is_also_a_database_constraint(batch_factory, users):
    admin = users[Role.PLATFORM_ADMIN]
    batch = batch_factory(Status.PENDING_APPROVAL, submitted_by=admin)
    with pytest.raises(IntegrityError), transaction.atomic():
        Batch.objects.filter(pk=batch.pk).update(decided_by=admin)


def test_decision_records_who_and_why(batch_factory, users):
    batch = batch_factory(Status.PENDING_APPROVAL, submitted_by=users[Role.OPERATOR])
    transition(batch.pk, Status.REJECTED, Actor(user=users[Role.PLATFORM_ADMIN]), reason="Wrong file")
    batch.refresh_from_db()
    assert batch.decided_by == users[Role.PLATFORM_ADMIN]
    assert batch.decision_reason == "Wrong file" and batch.decided_at is not None


def test_stop_reason_and_stage_counts_are_saved(batch_factory):
    batch = batch_factory(Status.LANDED, stage_counts={"landing": {"rows": 10}})
    transition(batch.pk, Status.STOPPED, SERVICE, reason="Held households above threshold",
               stage_counts={"transform": {"held": 3}})
    batch.refresh_from_db()
    assert batch.stop_reason == "Held households above threshold"
    assert batch.stage_counts == {"landing": {"rows": 10}, "transform": {"held": 3}}


def test_change_and_audit_are_one_transaction(batch_factory, monkeypatch):
    batch = batch_factory(Status.RECEIVED)

    def broken_audit(*args, **kwargs):
        raise RuntimeError("audit store unavailable")

    monkeypatch.setattr("apps.batches.status.audit", broken_audit)
    with pytest.raises(RuntimeError):
        transition(batch.pk, Status.LANDED, SERVICE)
    batch.refresh_from_db()
    assert batch.status == Status.RECEIVED
    assert not BatchEvent.objects.filter(batch=batch).exists()


def test_an_approved_batch_can_be_withdrawn_only_by_a_platform_admin_with_a_reason(batch_factory, users):
    batch = batch_factory(Status.APPROVED)
    with pytest.raises(PermissionDenied):
        transition(batch.pk, Status.STOPPED, SERVICE, reason="x")
    with pytest.raises(PermissionDenied):
        transition(batch.pk, Status.STOPPED, Actor(user=users[Role.OPERATOR]), reason="x")
    with pytest.raises(Conflict):
        transition(batch.pk, Status.STOPPED, Actor(user=users[Role.PLATFORM_ADMIN]), reason="  ")
    batch.refresh_from_db()
    assert batch.status == Status.APPROVED and not BatchEvent.objects.filter(batch=batch).exists()

    transition(batch.pk, Status.STOPPED, Actor(user=users[Role.PLATFORM_ADMIN]), reason="stub test data")
    batch.refresh_from_db()
    assert batch.status == Status.STOPPED and batch.stop_reason == "stub test data"
    assert AuditEntry.objects.filter(action="BATCH_STOPPED", target_id=str(batch.pk)).exists()
