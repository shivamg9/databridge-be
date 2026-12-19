"""Approval: maker-checker, the batch hash, return for correction, corrections, the approver view and the cct_load
trigger (exactly once, whatever is clicked or restarted). Airflow is replaced by a fake; nothing leaves the process."""

from datetime import timedelta

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction

from apps.accounts.roles import Role
from apps.audit.models import AuditEntry
from apps.batches import batch_hash
from apps.batches.approval import load_run_id, reconcile_load_triggers
from apps.batches.models import Batch
from apps.batches.review import Masker, spread
from apps.batches.status import Actor, transition
from apps.orchestration.models import JobRun
from apps.records.models import RejectedHousehold, StagedHousehold, StagedMember

from .test_upload import XLSX_HEAD, FakeAirflow, FakeStore, source  # noqa: F401 - source is a fixture

JOBS = Actor(service="databridge-jobs", origin="jobs")


@pytest.fixture(autouse=True)
def destination(db):
    from apps.sources.models import Destination

    return Destination.objects.create(code="nsipa-registry", name="NSIPA Registry", connector_type="nsipa_registry",
                                      endpoint="http://stub:8090", config={})


@pytest.fixture
def airflow(monkeypatch):
    fake = FakeAirflow()
    monkeypatch.setattr("apps.batches.approval.client", lambda: fake)
    return fake


def checked_batch(source, uploader, households=3, members=2, held=(), status="PENDING_APPROVAL", **fields):
    """A batch the jobs engine has checked: staged households, the hash stored at TRANSFORMED."""
    batch = Batch.objects.create(status="LANDED", source=source, mapping=source.mappings.first(), submitted_by=uploader,
                                 file_name="people.xlsx", file_checksum="ab" * 32, **fields)
    row = 0
    for h in range(households):
        serial = f"HH-{h:04d}"
        StagedHousehold.objects.create(batch=batch, serial=serial, name=f"House {h}", member_count=members,
                                       content_hash=f"{h:064d}", idempotency_key=f"{batch.pk}:{serial}")
        for m in range(members):
            row += 1
            StagedMember.objects.create(batch=batch, row_no=row, serial=serial, content_hash=f"{row:064d}", record={
                "given_name": f"Amina{row}", "family_name": "Bello", "nin": f"1234567{row:04d}",
                "phone_number": f"+23480000{row:05d}", "account_number": "0123456789", "bvn": "22212345678",
                "birth_date": "1990-04-02", "pregnant": True, "is_household_head": m == 0})
    for serial in held:
        RejectedHousehold.objects.create(batch=batch, serial=serial, reason="FAILED_ROWS", row_count=1, failed_rows=1)
    transition(batch.pk, "TRANSFORMED", JOBS, stage_counts={"transform": {"households": households + len(held),
               "valid_households": households, "held_households": len(held)}})
    if status == "PENDING_APPROVAL":
        transition(batch.pk, "PENDING_APPROVAL", JOBS)
    batch.refresh_from_db()
    return batch


def decide(client, batch, **body):
    return client.post(f"/api/v1/approvals/{batch.pk}/", body, format="json")


@pytest.fixture
def admins(make_user):
    return make_user(Role.PLATFORM_ADMIN, "admin-a@test.local"), make_user(Role.PLATFORM_ADMIN, "admin-b@test.local")


# ---- the batch hash ------------------------------------------------------------------------------------------

def test_hash_is_stored_at_transformed_and_is_stable(users, source):
    batch = checked_batch(source, users[Role.OPERATOR])
    assert len(batch.batch_hash) == 64
    assert batch_hash.compute(batch.pk) == (batch.batch_hash, 3)
    assert batch_hash.compute(batch.pk)[0] == batch.batch_hash  # same every time


def test_hash_changes_when_a_staged_value_changes(users, source):
    batch = checked_batch(source, users[Role.OPERATOR])
    m = StagedMember.objects.filter(batch=batch).first()
    StagedMember.objects.filter(batch=batch, row_no=m.row_no).update(record={**m.record, "given_name": "Changed"})
    assert batch_hash.compute(batch.pk)[0] != batch.batch_hash


def test_hash_mismatch_blocks_approval_and_is_audited(users, client_for, source, airflow):
    batch = checked_batch(source, users[Role.OPERATOR])
    StagedHousehold.objects.filter(batch=batch, serial="HH-0001").delete()
    r = decide(client_for(users[Role.PLATFORM_ADMIN]), batch, decision="APPROVE")
    assert r.status_code == 409 and r.json()["code"] == "batch_changed"
    batch.refresh_from_db()
    assert batch.status == "PENDING_APPROVAL" and airflow.calls == []
    denied = AuditEntry.objects.get(action="BATCH_APPROVAL_DENIED", target_id=str(batch.pk))
    assert denied.outcome == "DENIED" and denied.detail["code"] == "batch_changed"


def test_missing_stored_hash_blocks_approval(users, client_for, source, airflow):
    batch = checked_batch(source, users[Role.OPERATOR])
    Batch.objects.filter(pk=batch.pk).update(batch_hash="")
    r = decide(client_for(users[Role.PLATFORM_ADMIN]), batch, decision="APPROVE")
    assert r.status_code == 409 and r.json()["code"] == "batch_changed"


def test_nothing_staged_cannot_be_approved(users, client_for, source, airflow):
    batch = checked_batch(source, users[Role.OPERATOR], households=0, held=["HH-9"])
    r = decide(client_for(users[Role.PLATFORM_ADMIN]), batch, decision="APPROVE")
    assert r.status_code == 409 and r.json()["code"] == "nothing_to_load"


# ---- maker-checker -------------------------------------------------------------------------------------------

def test_uploader_cannot_approve_even_as_platform_admin(admins, client_for, source, airflow):
    a, b = admins
    batch = checked_batch(source, a)
    r = decide(client_for(a), batch, decision="APPROVE")
    assert r.status_code == 403 and r.json()["code"] == "same_person"
    assert Batch.objects.get(pk=batch.pk).status == "PENDING_APPROVAL" and airflow.calls == []
    assert AuditEntry.objects.filter(action="BATCH_APPROVAL_DENIED", actor=a, detail__code="same_person").exists()
    r = decide(client_for(a), batch, decision="RETURN", route="BAD_VALUES", reason="x")
    assert r.status_code == 403
    assert decide(client_for(b), batch, decision="APPROVE").status_code == 200


@pytest.mark.parametrize("role", [Role.READ_ONLY, Role.OPERATOR])
def test_only_platform_admin_decides(users, client_for, source, airflow, role, make_user):
    batch = checked_batch(source, make_user(Role.OPERATOR, "someone@test.local"))
    assert decide(client_for(users[role]), batch, decision="APPROVE").status_code == 403


def test_database_refuses_decider_equal_to_submitter(users, source):
    batch = checked_batch(source, users[Role.OPERATOR])
    with pytest.raises(IntegrityError), transaction.atomic():
        Batch.objects.filter(pk=batch.pk).update(decided_by=users[Role.OPERATOR])


# ---- approve and the cct_load trigger ------------------------------------------------------------------------

def test_approve_sets_approved_audits_and_triggers_once(users, client_for, source, airflow):
    batch = checked_batch(source, users[Role.OPERATOR])
    r = decide(client_for(users[Role.PLATFORM_ADMIN]), batch, decision="APPROVE")
    assert r.status_code == 200, r.content
    body = r.json()
    assert body["batch"]["status"] == "APPROVED" and body["load_started"] is True
    assert body["batch"]["decided_by"] == users[Role.PLATFORM_ADMIN].email
    assert airflow.calls == [("cct_load", f"cct_load__{batch.pk}", {"batch_id": str(batch.pk)})]
    assert JobRun.objects.get(run_id=f"cct_load__{batch.pk}").state == JobRun.State.QUEUED
    assert AuditEntry.objects.filter(action="BATCH_APPROVED", target_id=str(batch.pk)).count() == 1
    assert AuditEntry.objects.filter(action="LOAD_TRIGGERED", target_id=str(batch.pk)).count() == 1


def test_approve_clicked_twice_triggers_once(users, client_for, source, airflow):
    batch = checked_batch(source, users[Role.OPERATOR])
    c = client_for(users[Role.PLATFORM_ADMIN])
    assert decide(c, batch, decision="APPROVE").status_code == 200
    second = decide(c, batch, decision="APPROVE")
    assert second.status_code == 409 and second.json()["code"] == "already_decided"
    assert len(airflow.calls) == 1
    assert AuditEntry.objects.filter(action="BATCH_APPROVED", target_id=str(batch.pk)).count() == 1


def test_trigger_failure_keeps_approved_records_job_run_and_retry_starts_once(users, client_for, source, airflow):
    batch = checked_batch(source, users[Role.OPERATOR])
    airflow.fail = True
    r = decide(client_for(users[Role.PLATFORM_ADMIN]), batch, decision="APPROVE")
    assert r.status_code == 200 and r.json()["load_started"] is False
    assert r.json()["batch"]["status"] == "APPROVED"
    job = JobRun.objects.get(run_id=load_run_id(batch.pk))
    assert job.state == JobRun.State.TRIGGER_FAILED and "could not be reached" in job.last_error
    detail = client_for(users[Role.OPERATOR]).get(f"/api/v1/batches/{batch.pk}/").json()
    assert detail["can_start_load"] is True and detail["load_run"]["state"] == "TRIGGER_FAILED"

    airflow.fail = False
    op = client_for(users[Role.OPERATOR])
    r = op.post(f"/api/v1/batches/{batch.pk}/start-load/")
    assert r.status_code == 200 and r.json()["started"] is True
    r = op.post(f"/api/v1/batches/{batch.pk}/start-load/")  # the retry button clicked again
    assert r.status_code == 200 and r.json()["started"] is True
    assert [c[1] for c in airflow.calls] == [f"cct_load__{batch.pk}"] * 2  # one failed, one started
    assert len(airflow.runs) == 1
    assert op.get(f"/api/v1/batches/{batch.pk}/").json()["can_start_load"] is False


def test_airflow_409_counts_as_started(users, client_for, source, airflow):
    batch = checked_batch(source, users[Role.OPERATOR])
    airflow.runs.add(load_run_id(batch.pk))  # the run exists already (e.g. started before a restart)
    r = decide(client_for(users[Role.PLATFORM_ADMIN]), batch, decision="APPROVE")
    assert r.json()["load_started"] is True
    assert JobRun.objects.get(run_id=load_run_id(batch.pk)).state == JobRun.State.QUEUED


def test_start_load_refused_unless_approved(users, client_for, source, airflow):
    batch = checked_batch(source, users[Role.OPERATOR])
    r = client_for(users[Role.OPERATOR]).post(f"/api/v1/batches/{batch.pk}/start-load/")
    assert r.status_code == 409 and r.json()["code"] == "not_approved" and airflow.calls == []
    assert client_for(users[Role.READ_ONLY]).post(f"/api/v1/batches/{batch.pk}/start-load/").status_code == 403


def _age(batch, seconds):
    old = batch.status_changed_at - timedelta(seconds=seconds)
    Batch.objects.filter(pk=batch.pk).update(status_changed_at=old)
    JobRun.objects.filter(batch=batch).update(created_at=old)


def test_restart_between_approval_and_trigger_is_picked_up_by_reconciler(users, source, airflow, service_client, settings):
    batch = checked_batch(source, users[Role.OPERATOR])
    # The approval transaction committed (APPROVED, audit, job_run REQUESTED); the process stopped before the trigger.
    transition(batch.pk, "APPROVED", Actor(user=users[Role.PLATFORM_ADMIN]))
    JobRun.objects.create(batch=batch, dag_id="cct_load", run_id=load_run_id(batch.pk))
    assert service_client.post("/internal/v1/load-triggers/reconcile/").json()["checked"] == 0  # may still be in flight
    _age(Batch.objects.get(pk=batch.pk), settings.AIRFLOW["load_trigger_grace_seconds"] + 1)
    body = service_client.post("/internal/v1/load-triggers/reconcile/").json()
    assert body == {"checked": 1, "started": [str(batch.pk)], "failed": []}
    assert service_client.post("/internal/v1/load-triggers/reconcile/").json()["checked"] == 0  # every 5 min: nothing
    assert len(airflow.calls) == 1


def test_reconciler_retries_failed_trigger_and_reports_still_failing(users, client_for, source, airflow, settings):
    batch = checked_batch(source, users[Role.OPERATOR])
    airflow.fail = True
    decide(client_for(users[Role.PLATFORM_ADMIN]), batch, decision="APPROVE")
    _age(Batch.objects.get(pk=batch.pk), settings.AIRFLOW["load_trigger_grace_seconds"] + 1)
    assert reconcile_load_triggers(JOBS)["failed"] == [str(batch.pk)]
    airflow.fail = False
    assert reconcile_load_triggers(JOBS)["started"] == [str(batch.pk)]
    assert reconcile_load_triggers(JOBS)["checked"] == 0
    assert len(airflow.runs) == 1


def test_reconciler_leaves_runs_that_airflow_already_has(users, client_for, source, airflow, settings):
    batch = checked_batch(source, users[Role.OPERATOR])
    decide(client_for(users[Role.PLATFORM_ADMIN]), batch, decision="APPROVE")
    for state in (JobRun.State.RUNNING, JobRun.State.FAILED, JobRun.State.SUCCESS):
        JobRun.objects.filter(batch=batch).update(state=state)
        _age(Batch.objects.get(pk=batch.pk), settings.AIRFLOW["load_trigger_grace_seconds"] + 1)
        assert reconcile_load_triggers(JOBS)["checked"] == 0
    assert len(airflow.calls) == 1


def test_reconcile_needs_service_token(client_for, users):
    assert client_for(users[Role.PLATFORM_ADMIN]).post("/internal/v1/load-triggers/reconcile/").status_code in (401, 403)


# ---- return for correction ------------------------------------------------------------------------------------

@pytest.mark.parametrize("route", ["WRONG_FILE", "BAD_VALUES"])
def test_return_routes_reject_with_reason_and_are_final(users, client_for, source, airflow, route):
    batch = checked_batch(source, users[Role.OPERATOR])
    c = client_for(users[Role.PLATFORM_ADMIN])
    r = decide(c, batch, decision="RETURN", route=route, reason="Phone numbers are missing a digit")
    assert r.status_code == 200, r.content
    b = r.json()["batch"]
    assert b["status"] == "REJECTED" and b["reject_route"] == route
    assert b["decision_reason"] == "Phone numbers are missing a digit" and r.json()["load_started"] is None
    entry = AuditEntry.objects.get(action="BATCH_REJECTED", target_id=str(batch.pk))
    assert entry.detail["route"] == route
    assert decide(c, batch, decision="APPROVE").status_code == 409  # final for this batch
    assert decide(c, batch, decision="RETURN", route=route, reason="again").status_code == 409
    assert airflow.calls == []


@pytest.mark.parametrize("body,field", [
    ({"decision": "RETURN", "route": "BAD_VALUES", "reason": "  "}, "reason"),
    ({"decision": "RETURN", "route": "BAD_VALUES"}, "reason"),
    ({"decision": "RETURN", "reason": "x"}, "route"),
    ({"decision": "RETURN", "route": "SUSPICIOUS_UPDATES", "reason": "x"}, "route"),
    ({"decision": "MAYBE"}, "decision"),
])
def test_return_needs_route_and_reason(users, client_for, source, body, field):
    batch = checked_batch(source, users[Role.OPERATOR])
    r = client_for(users[Role.PLATFORM_ADMIN]).post(f"/api/v1/approvals/{batch.pk}/", body, format="json")
    assert r.status_code == 400 and field in str(r.json())
    assert Batch.objects.get(pk=batch.pk).status == "PENDING_APPROVAL"


def test_batch_not_awaiting_approval_cannot_be_decided(users, client_for, source):
    batch = checked_batch(source, users[Role.OPERATOR], status="TRANSFORMED")
    r = decide(client_for(users[Role.PLATFORM_ADMIN]), batch, decision="APPROVE")
    assert r.status_code == 409 and r.json()["code"] == "already_decided"


def test_jobs_engine_cannot_approve(users, source, service_client):
    batch = checked_batch(source, users[Role.OPERATOR])
    r = service_client.post(f"/internal/v1/batches/{batch.pk}/status/", {"to": "APPROVED"}, format="json")
    assert r.status_code == 403


# ---- corrections ---------------------------------------------------------------------------------------------

@pytest.fixture
def uploads(monkeypatch):
    store, airflow = FakeStore(), FakeAirflow()
    monkeypatch.setattr("apps.batches.ingest.filestore.put_stream", store.put_stream)
    monkeypatch.setattr("apps.batches.ingest.filestore.delete", store.delete)
    monkeypatch.setattr("apps.batches.ingest.client", lambda: airflow)
    return airflow


def upload(client, data, parent=None):
    body = {"source": "nassco-nsr", "file": SimpleUploadedFile("fixed.xlsx", data)}
    if parent:
        body["parent_batch_id"] = str(parent)
    return client.post("/api/v1/uploads/", body, format="multipart")


def test_corrected_upload_links_to_parent(users, client_for, source, uploads):
    parent = checked_batch(source, users[Role.OPERATOR], held=["HH-0100"])
    r = upload(client_for(users[Role.OPERATOR]), XLSX_HEAD + b"fixed", parent.pk)
    assert r.status_code == 201, r.content
    assert r.json()["batch"]["parent_batch_id"] == str(parent.pk)
    child = Batch.objects.get(pk=r.json()["batch"]["id"])
    assert child.parent_id == parent.pk
    assert child.events.first().detail["corrects"] == str(parent.pk)


def test_corrected_upload_parent_must_exist_and_share_source(users, client_for, source, uploads):
    from apps.sources.models import Source

    c = client_for(users[Role.OPERATOR])
    r = upload(c, XLSX_HEAD + b"a", "00000000-0000-0000-0000-000000000001")
    assert r.status_code == 422 and r.json()["code"] == "parent_not_found"
    other = Source.objects.create(code="other", name="Other", display_order=2)
    foreign = Batch.objects.create(source=other, status="REJECTED", file_name="x.xlsx")
    r = upload(c, XLSX_HEAD + b"b", foreign.pk)
    assert r.status_code == 422 and r.json()["code"] == "parent_other_source"
    assert not Batch.objects.filter(file_name="fixed.xlsx").exists()


def test_batch_cannot_be_its_own_parent(batch_factory):
    b = batch_factory()
    with pytest.raises(IntegrityError), transaction.atomic():
        Batch.objects.filter(pk=b.pk).update(parent=b)


def test_combined_accounting_for_held_households(users, client_for, source):
    op = users[Role.OPERATOR]
    first = checked_batch(source, op, households=2, held=["HH-0100", "HH-0101", "HH-0102"])
    # A correction that brings back two of the three held households (and one new household).
    fix = Batch.objects.create(status="PENDING_APPROVAL", source=source, parent=first, submitted_by=op, file_name="fix.xlsx")
    for serial in ("HH-0100", "HH-0101", "HH-0999"):
        StagedHousehold.objects.create(batch=fix, serial=serial, member_count=1, content_hash="0" * 64, idempotency_key=serial)
    # A correction that was returned brings back nothing.
    Batch.objects.create(status="REJECTED", source=source, parent=fix, submitted_by=op, file_name="bad.xlsx")
    for viewed in (first, fix):
        acc = client_for(op).get(f"/api/v1/batches/{viewed.pk}/").json()["corrections"]
        assert acc["root_batch_id"] == str(first.pk)
        assert acc["households_first"] == 5 and acc["accepted_first"] == 2 and acc["to_correct"] == 3
        assert [(c["file_name"], c["households"]) for c in acc["corrections"]] == [("fix.xlsx", 2), ("bad.xlsx", 0)]
        assert acc["still_open"] == 1


def test_accounting_for_a_returned_batch_counts_every_household(users, client_for, source, airflow):
    op = users[Role.OPERATOR]
    first = checked_batch(source, op, households=3, held=["HH-0100"])
    decide(client_for(users[Role.PLATFORM_ADMIN]), first, decision="RETURN", route="WRONG_FILE", reason="Wrong district")
    acc = client_for(op).get(f"/api/v1/batches/{first.pk}/").json()["corrections"]
    assert acc["accepted_first"] == 0 and acc["to_correct"] == 4 and acc["still_open"] == 4


# ---- the approver's view -------------------------------------------------------------------------------------

def test_spread_covers_the_whole_batch():
    assert spread(5, 10) == [0, 1, 2, 3, 4]
    assert spread(1000, 10) == [0, 100, 200, 300, 400, 500, 600, 700, 800, 900]
    assert spread(0, 10) == [] and spread(10, 0) == []


def test_masker_rules():
    m = Masker({"masking": {"last4": ["nin", "phone_number", "account_number", "bvn"], "min_hidden": 3},
                "fields": [{"name": "nin", "pii": True}, {"name": "phone_number", "pii": True},
                           {"name": "given_name", "pii": True, "type": "string"},
                           {"name": "birth_date", "pii": True, "type": "date"},
                           {"name": "latitude", "pii": True, "type": "decimal"},
                           {"name": "pregnant", "pii": True, "sensitive_personal": True, "type": "boolean"},
                           {"name": "sex", "type": "enum"}]})
    out = m.record({"nin": "12345678901", "phone_number": "+2348012345678", "given_name": "Amina",
                    "birth_date": "1990-04-02", "latitude": 9.05, "pregnant": True, "sex": "1"})
    assert out == {"nin": "*******8901", "phone_number": "**********5678", "given_name": "A****",
                   "birth_date": "1990-**-**", "sex": "1"}
    assert m.value("nin", "12") == "***12"


def test_approver_view_has_masked_sample_counts_and_uploader_flag(users, client_for, source, settings):
    from apps.settings.models import AppSetting

    AppSetting.objects.update_or_create(key="approver_sample_size", defaults={"value": 4})
    batch = checked_batch(source, users[Role.OPERATOR], households=5, members=2)
    admin = client_for(users[Role.PLATFORM_ADMIN]).get(f"/api/v1/approvals/{batch.pk}/").json()
    assert admin["batch"]["file_name"] == "people.xlsx" and admin["batch"]["file_checksum"] == "ab" * 32
    assert admin["batch"]["submitted_by"] == users[Role.OPERATOR].email
    assert admin["counts"]["valid_households"] == 5
    assert admin["is_uploader"] is False and admin["can_decide"] is True
    assert [r["row_no"] for r in admin["sample"]] == [1, 3, 6, 8]
    values = admin["sample"][0]["values"]
    for field, clear in (("nin", "12345670001"), ("phone_number", "+2348000000001"),
                         ("account_number", "0123456789"), ("bvn", "22212345678")):
        assert values[field] != clear and values[field].endswith(clear[-4:]) and values[field].startswith("***")
    assert values["given_name"].startswith("A*") and "pregnant" not in values
    assert "Amina1" not in str(admin) and "12345670001" not in str(admin)
    names = [c["name"] for c in admin["sample_columns"]]
    assert "nin" in names and "pregnant" not in names
    mine = client_for(users[Role.OPERATOR]).get(f"/api/v1/approvals/{batch.pk}/").json()
    assert mine["is_uploader"] is True and mine["can_decide"] is False
    ro = client_for(users[Role.READ_ONLY]).get(f"/api/v1/approvals/{batch.pk}/").json()
    assert ro["can_decide"] is False


def test_approver_view_leaves_out_household_held_reason(users, client_for, source):
    from apps.records.models import RejectedRow

    batch = checked_batch(source, users[Role.OPERATOR], held=["HH-0100"])
    RejectedRow.objects.create(batch=batch, row_no=90, serial="HH-0100", outcome="FAILED", raw={},
                               issues=[{"rule": "FIELD_VALIDATION_FAILED", "field": "nin", "reason": "bad"}])
    RejectedRow.objects.create(batch=batch, row_no=91, serial="HH-0100", outcome="HELD", raw={},
                               issues=[{"rule": "HOUSEHOLD_HELD", "field": "", "reason": "held"}])
    rules = [r["rule"] for r in client_for(users[Role.PLATFORM_ADMIN]).get(f"/api/v1/approvals/{batch.pk}/").json()["reject_reasons"]]
    assert rules == ["FIELD_VALIDATION_FAILED"]


def test_approvals_list_shows_only_pending_newest_first(users, client_for, source):
    a = checked_batch(source, users[Role.OPERATOR])
    b = checked_batch(source, users[Role.OPERATOR])
    checked_batch(source, users[Role.OPERATOR], status="TRANSFORMED")
    r = client_for(users[Role.READ_ONLY]).get("/api/v1/approvals/").json()
    assert [x["id"] for x in r["results"]] == [str(b.pk), str(a.pk)]


def test_approval_sets_the_destination_and_needs_one(users, client_for, source, airflow, destination):
    batch = checked_batch(source, users[Role.OPERATOR])
    assert decide(client_for(users[Role.PLATFORM_ADMIN]), batch, decision="APPROVE").status_code == 200
    assert Batch.objects.get(pk=batch.pk).destination_id == destination.pk
    destination.enabled = False
    destination.save()
    other = checked_batch(source, users[Role.OPERATOR])
    r = decide(client_for(users[Role.PLATFORM_ADMIN]), other, decision="APPROVE")
    assert r.status_code == 409 and r.json()["code"] == "no_destination"
    assert Batch.objects.get(pk=other.pk).status == "PENDING_APPROVAL"


def test_changing_the_hash_chunk_setting_does_not_block_a_waiting_batch(users, source, settings):
    batch = checked_batch(source, users[Role.OPERATOR])
    settings.BATCH_HASH_CHUNK_ROWS = 1
    batch.refresh_from_db()
    assert batch_hash.compute(batch.pk, batch_hash.chunk_rows_for(batch))[0] == batch.batch_hash
    assert batch_hash.compute(batch.pk, 1)[0] != batch.batch_hash  # the chunk size is part of the hash
