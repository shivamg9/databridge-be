"""Deliveries: stored once, one attempt at a time, an unknown outcome is never sent again automatically, and the two
actions a person takes on it. Airflow is replaced by a fake."""

from datetime import datetime, timezone

import pytest

from apps.accounts.roles import Role
from apps.audit.models import AuditEntry
from apps.batches.models import Batch, NsrDelivery, NsrDeliveryHousehold
from apps.orchestration.models import JobRun
from apps.sources.models import Destination

from .test_upload import FakeAirflow

TS = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc).isoformat()


@pytest.fixture
def airflow(monkeypatch):
    fake = FakeAirflow()
    monkeypatch.setattr("apps.batches.deliveries.client", lambda: fake)
    return fake


@pytest.fixture
def destination(db):
    return Destination.objects.create(code="nsipa-registry", name="NSIPA Registry", connector_type="nsipa_registry",
                                      endpoint="http://stub:8090", config={"households_per_message": 2})


@pytest.fixture
def loading(batch_factory, destination):
    return batch_factory("LOADING", destination=destination)


def packed(batch, n=2, per=2):
    out = []
    for seq in range(n):
        hh = [{"position": i, "serial": f"HH-{seq}-{i}", "content_hash": f"{seq}{i}".ljust(64, "0"),
               "idempotency_key": f"{batch.pk}:{seq}{i}", "member_count": 3} for i in range(per)]
        out.append({"seq": seq, "idempotency_key": f"{batch.pk}:msg{seq}", "message_id": f"CCTDB-1-{seq:012d}-{str(batch.pk)[:4]}",
                    "message_timestamp": TS, "format": "records", "body_bytes": 900, "households": hh})
    return out


def store(service_client, batch, items, destination):
    return service_client.put(f"/internal/v1/batches/{batch.pk}/deliveries/",
                              {"destination": destination.pk, "deliveries": items}, format="json")


def start(service_client, d):
    return service_client.post(f"/internal/v1/deliveries/{d}/attempt-start/")


def result(service_client, d, **body):
    return service_client.post(f"/internal/v1/deliveries/{d}/attempt-result/", body, format="json")


# ---- stored once ---------------------------------------------------------------------------------------------

def test_pack_is_stored_once_and_a_repeat_returns_it(service_client, loading, destination):
    items = packed(loading)
    r = store(service_client, loading, items, destination)
    assert r.status_code == 201 and [d["seq"] for d in r.json()] == [0, 1]
    assert r.json()[0]["record_count"] == 6 and r.json()[0]["status"] == "PENDING"
    again = store(service_client, loading, items, destination)
    assert again.status_code == 200 and [d["id"] for d in again.json()] == [d["id"] for d in r.json()]
    other = packed(loading, n=1)
    other[0]["idempotency_key"] = "different households, different key"
    assert store(service_client, loading, other, destination).status_code == 409
    assert NsrDelivery.objects.filter(batch=loading).count() == 2


def test_pack_may_be_stored_in_pages_and_resumed(service_client, loading, destination):
    items = packed(loading, n=5)
    assert store(service_client, loading, items[:2], destination).status_code == 201
    r = store(service_client, loading, items[1:4], destination)  # a resumed pack repeats the last page
    assert r.status_code == 201 and [d["seq"] for d in r.json()] == [1, 2, 3]
    store(service_client, loading, items[4:], destination)
    assert NsrDelivery.objects.filter(batch=loading).count() == 5
    light = service_client.get(f"/internal/v1/batches/{loading.pk}/deliveries/?light=true").json()
    assert [d["seq"] for d in light] == [0, 1, 2, 3, 4] and "households" not in light[0]
    summary = service_client.get(f"/internal/v1/batches/{loading.pk}/deliveries/summary/").json()
    assert summary["deliveries"] == 5 and summary["members"] == 30 and summary["by_status"] == {"PENDING": 5}
    assert summary["members_by_household_status"] == {"PENDING": 30} and len(summary["not_received"]) == 5


def test_a_household_belongs_to_one_delivery_per_batch(service_client, loading, destination):
    from django.db import IntegrityError, transaction

    store(service_client, loading, packed(loading), destination)
    d = NsrDelivery.objects.filter(batch=loading).first()
    with pytest.raises(IntegrityError), transaction.atomic():
        NsrDeliveryHousehold.objects.create(delivery=d, batch=loading, position=9, serial="HH-0-0", content_hash="x",
                                            idempotency_key="new-key", member_count=1)


# ---- attempts ------------------------------------------------------------------------------------------------

def test_accepted_attempt_marks_households_with_the_ack(service_client, loading, destination):
    d = store(service_client, loading, packed(loading), destination).json()[0]["id"]
    assert start(service_client, d).json()["status"] == "SENDING"
    r = result(service_client, d, outcome="ACCEPTED", http_status=200, duration_ms=12,
               ack={"ack_status": "ACK", "correlation_id": "corr-1"})
    body = r.json()
    assert body["status"] == "ACCEPTED" and body["correlation_id"] == "corr-1" and body["attempt_count"] == 1
    assert {h["status"] for h in body["households"]} == {"ACCEPTED"}
    assert start(service_client, d).status_code == 409  # never sent again


def test_refused_attempt_keeps_the_reason_per_household(service_client, loading, destination):
    d = store(service_client, loading, packed(loading), destination).json()[0]["id"]
    start(service_client, d)
    body = result(service_client, d, outcome="REJECTED", http_status=422, reason="NSIPA Registry rejected the message (HTTP 422)").json()
    assert body["status"] == "REJECTED"
    assert {(h["status"], h["reason"]) for h in body["households"]} == {("REFUSED", "NSIPA Registry rejected the message (HTTP 422)")}


def test_retry_before_sending_goes_back_to_pending_until_retries_are_used_up(service_client, loading, destination):
    d = store(service_client, loading, packed(loading), destination).json()[0]["id"]
    start(service_client, d)
    assert result(service_client, d, outcome="RETRY", http_status=503, reason="busy").json()["status"] == "PENDING"
    start(service_client, d)
    body = result(service_client, d, outcome="RETRY", final=True, http_status=503, reason="busy; retries used up").json()
    assert body["status"] == "DELIVERY_FAILED" and body["attempt_count"] == 2
    assert {h["status"] for h in body["households"]} == {"NOT_SENT"}
    assert len(NsrDelivery.objects.get(pk=d).attempts) == 2


def test_uncertain_outcome_is_confirmation_pending_and_never_sent_automatically(service_client, loading, destination):
    d = store(service_client, loading, packed(loading), destination).json()[0]["id"]
    start(service_client, d)
    body = result(service_client, d, outcome="UNCERTAIN", error_code="TIMEOUT",
                  reason="No answer from NSIPA Registry within 20000 ms; the message may have been received").json()
    assert body["status"] == "CONFIRMATION_PENDING"
    r = start(service_client, d)
    assert r.status_code == 409 and r.json()["code"] == "not_sendable"


def test_attempt_in_progress_cannot_be_started_twice(service_client, loading, destination):
    d = store(service_client, loading, packed(loading), destination).json()[0]["id"]
    start(service_client, d)
    r = start(service_client, d)
    assert r.status_code == 409 and r.json()["code"] == "in_flight"
    second = NsrDelivery.objects.get(batch=loading, seq=1).pk
    assert result(service_client, second, outcome="ACCEPTED").status_code == 409  # no attempt in progress


def test_close_turns_an_interrupted_send_into_confirmation_pending(service_client, loading, destination):
    first, second = (d["id"] for d in store(service_client, loading, packed(loading), destination).json())
    start(service_client, first)  # the worker stopped here
    assert service_client.post(f"/internal/v1/deliveries/{first}/close/").json()["status"] == "CONFIRMATION_PENDING"
    assert service_client.post(f"/internal/v1/deliveries/{second}/close/").json()["status"] == "DELIVERY_FAILED"
    assert service_client.post(f"/internal/v1/deliveries/{second}/close/").json()["status"] == "DELIVERY_FAILED"  # safe twice


# ---- a person's actions ---------------------------------------------------------------------------------------

def pending_delivery(service_client, batch, destination):
    d = store(service_client, batch, packed(batch), destination).json()[0]["id"]
    start(service_client, d)
    result(service_client, d, outcome="UNCERTAIN", reason="timeout after sending")
    return d


def test_send_again_needs_the_check_and_a_note_then_starts_cct_retry_once(service_client, loading, destination,
                                                                         users, client_for, airflow):
    d = pending_delivery(service_client, loading, destination)
    op = client_for(users[Role.OPERATOR])
    url = f"/api/v1/deliveries/{d}/send-again/"
    assert op.post(url, {"confirm_not_received": False, "note": "Checked the registry: not there"}, format="json").status_code == 400
    assert op.post(url, {"confirm_not_received": True, "note": "short"}, format="json").status_code == 400
    r = op.post(url, {"confirm_not_received": True, "note": "Checked the registry: not there"}, format="json")
    assert r.status_code == 200 and r.json()["delivery"]["status"] == "RESEND_REQUESTED" and r.json()["started"] is True
    assert airflow.calls == [("cct_retry", f"cct_retry__{d}__1", {"batch_id": str(loading.pk), "delivery_id": d})]
    assert op.post(url, {"confirm_not_received": True, "note": "Checked the registry: not there"}, format="json").status_code == 409
    assert len(airflow.calls) == 1
    entry = AuditEntry.objects.get(action="NSR_SEND_AGAIN", target_id=d)
    assert entry.detail["previous_status"] == "CONFIRMATION_PENDING"
    # The jobs engine may now send it, once.
    assert start(service_client, d).json()["status"] == "SENDING"
    assert NsrDelivery.objects.get(pk=d).retry_budget_from == 1


def test_mark_received_accepts_the_households_and_reconciles(service_client, loading, destination, users, client_for, airflow):
    d = pending_delivery(service_client, loading, destination)
    r = client_for(users[Role.PLATFORM_ADMIN]).post(f"/api/v1/deliveries/{d}/mark-received/",
                                                    {"note": "Registry team confirmed both households", "correlation_id": "nsr-9"}, format="json")
    assert r.status_code == 200, r.content
    assert r.json()["delivery"]["status"] == "ACCEPTED" and r.json()["delivery"]["correlation_id"] == "nsr-9"
    assert set(NsrDeliveryHousehold.objects.filter(delivery_id=d).values_list("status", flat=True)) == {"ACCEPTED"}
    assert airflow.calls[0][1] == f"cct_retry__{d}__received"
    assert AuditEntry.objects.filter(action="NSR_MARKED_RECEIVED", target_id=d).exists()
    again = client_for(users[Role.PLATFORM_ADMIN]).post(f"/api/v1/deliveries/{d}/mark-received/", {"note": "Registry team confirmed"}, format="json")
    assert again.status_code == 409


def test_actions_refused_for_read_only_and_for_settled_deliveries(service_client, loading, destination, users, client_for, airflow):
    d = store(service_client, loading, packed(loading), destination).json()[0]["id"]
    ro = client_for(users[Role.READ_ONLY])
    assert ro.post(f"/api/v1/deliveries/{d}/send-again/", {"confirm_not_received": True, "note": "x" * 12}, format="json").status_code == 403
    op = client_for(users[Role.OPERATOR])
    assert op.post(f"/api/v1/deliveries/{d}/send-again/", {"confirm_not_received": True, "note": "x" * 12}, format="json").status_code == 409
    assert op.post(f"/api/v1/deliveries/{d}/mark-received/", {"note": "x" * 12}, format="json").status_code == 409
    assert airflow.calls == []


def test_send_again_when_airflow_is_down_is_saved_and_reconciled_later(service_client, loading, destination, users,
                                                                      client_for, airflow, monkeypatch):
    from apps.batches.approval import reconcile_load_triggers
    from apps.batches.status import Actor

    d = pending_delivery(service_client, loading, destination)
    airflow.fail = True
    r = client_for(users[Role.OPERATOR]).post(f"/api/v1/deliveries/{d}/send-again/",
                                              {"confirm_not_received": True, "note": "Checked: not received"}, format="json")
    assert r.json()["started"] is False and r.json()["delivery"]["status"] == "RESEND_REQUESTED"
    assert JobRun.objects.get(run_id=f"cct_retry__{d}__1").state == JobRun.State.TRIGGER_FAILED
    airflow.fail = False
    monkeypatch.setattr("apps.batches.approval.client", lambda: airflow)
    out = reconcile_load_triggers(Actor(service="databridge-jobs", origin="jobs"))
    assert out["started"] == [f"cct_retry__{d}__1"]
    assert JobRun.objects.get(run_id=f"cct_retry__{d}__1").state == JobRun.State.QUEUED


# ---- Send History ---------------------------------------------------------------------------------------------

def test_send_history_lists_newest_first_with_household_serials(service_client, loading, destination, users, client_for, batch_factory):
    store(service_client, loading, packed(loading, n=2, per=3), destination)
    other = batch_factory("LOADING", destination=destination)
    store(service_client, other, packed(other, n=1, per=1), destination)
    r = client_for(users[Role.READ_ONLY]).get("/api/v1/deliveries/").json()
    assert r["count"] == 3 and r["results"][0]["batch"] == str(other.pk)
    first = [x for x in r["results"] if x["batch"] == str(loading.pk)][-1]
    assert first["households"] == ["HH-0-0", "HH-0-1", "HH-0-2"] and first["can_send_again"] is False
    only = client_for(users[Role.READ_ONLY]).get(f"/api/v1/deliveries/?batch={loading.pk}&status=PENDING").json()
    assert only["count"] == 2
    assert "message" not in only["results"][0] and "payload" not in only["results"][0]


def test_internal_batch_shows_its_destination(service_client, loading, destination):
    body = service_client.get(f"/internal/v1/batches/{loading.pk}/").json()
    assert body["destination"]["connector_type"] == "nsipa_registry" and body["destination"]["endpoint"] == "http://stub:8090"


def test_upload_picks_the_only_enabled_destination(destination, source_with_upload):
    batch = source_with_upload()
    assert batch.destination_id == destination.pk


@pytest.fixture
def source_with_upload(users, client_for, monkeypatch):
    import json
    from pathlib import Path

    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.sources.models import Mapping, Source

    from .test_upload import XLSX_HEAD, FakeStore

    src = Source.objects.create(code="nassco-nsr", name="NASSCO", display_order=1, config={"accepted_types": ["xlsx"]})
    config = json.loads((Path(__file__).resolve().parents[2] / "sources" / "seed_data" / "nassco_mapping.json").read_text(encoding="utf-8"))
    Mapping.objects.create(source=src, version=1, status=Mapping.Status.PUBLISHED, config=config)
    store_, fake = FakeStore(), FakeAirflow()
    monkeypatch.setattr("apps.batches.ingest.filestore.put_stream", store_.put_stream)
    monkeypatch.setattr("apps.batches.ingest.client", lambda: fake)

    def go():
        r = client_for(users[Role.OPERATOR]).post("/api/v1/uploads/", {"source": "nassco-nsr", "file": SimpleUploadedFile("a.xlsx", XLSX_HEAD + b"9")},
                                                  format="multipart")
        return Batch.objects.get(pk=r.json()["batch"]["id"])

    return go


# ---- what the destination answered ---------------------------------------------------------------------------

def test_each_attempt_keeps_the_redacted_answer_and_details_show_it_with_the_ack(service_client, loading, destination,
                                                                                 client_for, users):
    d = store(service_client, loading, packed(loading, n=1), destination).json()[0]["id"]
    start(service_client, d)
    result(service_client, d, outcome="RETRY", http_status=503, reason="503", response_excerpt="<html> busy </html>")
    start(service_client, d)
    excerpt = '{"header":{"status":"succ"},"message":{"ack_status":"ACK","correlation_id":"c-9"}}'
    result(service_client, d, outcome="ACCEPTED", http_status=200, reason="ok",
           ack={"ack_status": "ACK", "status": "succ", "correlation_id": "c-9"}, response_excerpt=excerpt)

    body = client_for(users[Role.READ_ONLY]).get(f"/api/v1/deliveries/{d}/").json()
    assert [a["response_excerpt"] for a in body["attempts"]] == ["<html> busy </html>", excerpt]
    assert [a["http_status"] for a in body["attempts"]] == [503, 200]
    assert body["ack"]["correlation_id"] == "c-9"
    # The list stays light: no attempts, no ack.
    listed = client_for(users[Role.READ_ONLY]).get("/api/v1/deliveries/", {"batch": str(loading.pk)}).json()["results"][0]
    assert "attempts" not in listed and "ack" not in listed


def test_an_attempt_without_an_answer_shows_no_excerpt(service_client, loading, destination, client_for, users):
    d = store(service_client, loading, packed(loading, n=1), destination).json()[0]["id"]
    start(service_client, d)
    result(service_client, d, outcome="RETRY", final=True, error_code="ECONNREFUSED", reason="Could not reach")
    body = client_for(users[Role.READ_ONLY]).get(f"/api/v1/deliveries/{d}/").json()
    assert body["attempts"][0]["response_excerpt"] is None and body["ack"] is None
