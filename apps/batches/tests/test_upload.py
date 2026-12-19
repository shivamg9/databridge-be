"""Upload checks, the repeat-file stop, starting cct_ingest, the batch page and the rejects workbook.
The file store and Airflow are replaced by fakes; nothing leaves the process."""

import hashlib
import io
import json
from pathlib import Path

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from openpyxl import load_workbook

from apps.accounts.roles import Role
from apps.batches.models import Batch
from apps.batches.upload import check_upload, safe_name
from apps.orchestration.airflow import AirflowError, TriggerResult
from apps.orchestration.models import JobRun
from apps.records.models import RejectedRow
from apps.sources.models import Mapping, Source

XLSX_HEAD = b"PK\x03\x04" + b"\x00" * 60


class FakeStore:
    def __init__(self):
        self.objects, self.deleted = {}, []

    def put_stream(self, key, src, max_bytes, content_type):
        data = src.read()
        self.objects[key] = data
        return hashlib.sha256(data).hexdigest(), len(data)

    def delete(self, key):
        self.deleted.append(key)
        self.objects.pop(key, None)


class FakeAirflow:
    def __init__(self, fail=False):
        self.calls, self.fail, self.runs = [], fail, set()

    def trigger(self, dag_id, run_id, conf):
        self.calls.append((dag_id, run_id, conf))
        if self.fail:
            raise AirflowError("Airflow could not be reached")
        created = run_id not in self.runs
        self.runs.add(run_id)
        return TriggerResult(run_id=run_id, created=created)


@pytest.fixture
def source(db):
    src = Source.objects.create(code="nassco-nsr", name="NASSCO National Social Registry", display_order=1,
                                config={"accepted_types": ["csv", "xlsx"]})
    config = json.loads((Path(__file__).resolve().parents[2] / "sources" / "seed_data" / "nassco_mapping.json").read_text(encoding="utf-8"))
    Mapping.objects.create(source=src, version=1, status=Mapping.Status.PUBLISHED, config=config)
    return src


@pytest.fixture
def fakes(monkeypatch):
    store, airflow = FakeStore(), FakeAirflow()
    monkeypatch.setattr("apps.batches.ingest.filestore.put_stream", store.put_stream)
    monkeypatch.setattr("apps.batches.ingest.filestore.delete", store.delete)
    monkeypatch.setattr("apps.batches.ingest.client", lambda: airflow)
    return store, airflow


def post(client, name, data, source="nassco-nsr", content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"):
    return client.post("/api/v1/uploads/", {"source": source, "file": SimpleUploadedFile(name, data, content_type=content_type)}, format="multipart")


# ---- upload checks (pure) ------------------------------------------------------------------------------------------

def test_safe_name_strips_paths_and_unsafe_characters():
    assert safe_name("C:\\x\\..\\my file(1).xlsx") == "my_file_1_.xlsx"


@pytest.mark.parametrize("name,head,ok", [
    ("a.xlsx", XLSX_HEAD, True), ("a.xlsx", b"hello,world", False), ("a.csv", b"a,b\n1,2", True),
    ("a.csv", XLSX_HEAD, False), ("a.csv", b"<html><body>", False), ("a.csv", b"a,\x00b", False),
    ("a.csv", b"\xd0\xcf\x11\xe0", False), ("a.xlsm", XLSX_HEAD, False), ("a.xls", b"\xd0\xcf", False), ("a", b"x", False),
])
def test_signature_and_extension(name, head, ok):
    assert check_upload(name, 100, "", head, ["csv", "xlsx"], 1000).ok is ok


def test_size_and_mime_checks():
    assert not check_upload("a.csv", 0, "", b"a", ["csv"], 1000).ok
    assert not check_upload("a.csv", 1001, "", b"a", ["csv"], 1000).ok
    assert not check_upload("a.csv", 10, "image/png", b"a", ["csv"], 1000).ok


# ---- the endpoint ------------------------------------------------------------------------------------------------

def test_upload_creates_received_batch_and_starts_ingest_once(users, client_for, source, fakes):
    store, airflow = fakes
    r = post(client_for(users[Role.OPERATOR]), "people.xlsx", XLSX_HEAD + b"1")
    assert r.status_code == 201, r.content
    body = r.json()
    assert body["batch"]["status"] == "RECEIVED" and body["started"] is True
    batch = Batch.objects.get(pk=body["batch"]["id"])
    assert batch.file_checksum == hashlib.sha256(XLSX_HEAD + b"1").hexdigest() and batch.file_key in store.objects
    assert batch.mapping.version == 1 and batch.submitted_by == users[Role.OPERATOR]
    assert airflow.calls == [("cct_ingest", f"cct_ingest__{batch.pk}", {"batch_id": str(batch.pk)})]
    assert JobRun.objects.get(batch=batch).state == JobRun.State.QUEUED


def test_same_file_again_is_stopped_and_not_started(users, client_for, source, fakes):
    store, airflow = fakes
    client = client_for(users[Role.OPERATOR])
    first = post(client, "people.xlsx", XLSX_HEAD + b"same").json()["batch"]
    second = post(client, "renamed.xlsx", XLSX_HEAD + b"same").json()
    assert second["batch"]["status"] == "STOPPED" and second["started"] is False
    assert f"as batch {first['id']}" in second["batch"]["stop_reason"]
    assert len(airflow.calls) == 1 and len(store.deleted) == 1


def test_file_from_a_stopped_batch_may_be_uploaded_again(users, client_for, source, fakes):
    client = client_for(users[Role.OPERATOR])
    first = post(client, "people.xlsx", XLSX_HEAD + b"x").json()["batch"]
    Batch.objects.filter(pk=first["id"]).update(status="STOPPED")
    assert post(client, "people.xlsx", XLSX_HEAD + b"x").json()["batch"]["status"] == "RECEIVED"


def test_refused_file_is_recorded_as_stopped_and_nothing_stored(users, client_for, source, fakes):
    store, airflow = fakes
    r = post(client_for(users[Role.OPERATOR]), "people.xlsx", b"not a zip at all", content_type="text/plain")
    assert r.status_code == 201
    batch = r.json()["batch"]
    assert batch["status"] == "STOPPED" and "File signature" in batch["stop_reason"]
    assert store.objects == {} and airflow.calls == []


def test_too_large_is_refused_without_a_batch(users, client_for, source, fakes, settings):
    from apps.settings.models import AppSetting

    AppSetting.objects.create(key="max_upload_mb", value=1)
    r = post(client_for(users[Role.OPERATOR]), "big.xlsx", XLSX_HEAD + b"x" * (1024 * 1024 + 1))
    assert r.status_code == 413 and r.json()["code"] == "file_too_large" and not Batch.objects.exists()


def test_read_only_cannot_upload(users, client_for, source, fakes):
    assert post(client_for(users[Role.READ_ONLY]), "people.xlsx", XLSX_HEAD).status_code == 403


def test_unknown_source(users, client_for, source, fakes):
    assert post(client_for(users[Role.OPERATOR]), "people.xlsx", XLSX_HEAD, source="nope").status_code == 400


def test_airflow_down_keeps_batch_received_and_start_can_be_repeated(users, client_for, source, fakes, monkeypatch):
    down = FakeAirflow(fail=True)
    monkeypatch.setattr("apps.batches.ingest.client", lambda: down)
    client = client_for(users[Role.OPERATOR])
    body = post(client, "people.xlsx", XLSX_HEAD + b"down").json()
    assert body["batch"]["status"] == "RECEIVED" and body["started"] is False
    job = JobRun.objects.get(batch_id=body["batch"]["id"])
    assert job.state == JobRun.State.FAILED
    detail = client.get(f"/api/v1/batches/{body['batch']['id']}/").json()
    assert detail["can_restart"] is True

    up = FakeAirflow()
    monkeypatch.setattr("apps.batches.ingest.client", lambda: up)
    r = client.post(f"/api/v1/batches/{body['batch']['id']}/start/")
    assert r.status_code == 200 and r.json()["started"] is True
    assert client.post(f"/api/v1/batches/{body['batch']['id']}/start/").json()["note"] == "This batch was already started."
    job.refresh_from_db()
    assert job.state == JobRun.State.QUEUED and len(up.calls) == 2


def test_start_refused_unless_received(users, client_for, batch_factory):
    b = batch_factory(status="LANDED", file_key="k")
    assert client_for(users[Role.OPERATOR]).post(f"/api/v1/batches/{b.pk}/start/").status_code == 409


# ---- batch page -----------------------------------------------------------------------------------------------------

def test_batch_detail_has_timeline_and_reject_reasons_grouped_by_rule(users, client_for, source, batch_factory):
    from apps.batches.status import Actor, transition

    b = batch_factory(source=source, mapping=source.mappings.first())
    svc = Actor(service="databridge-jobs", origin="jobs")
    transition(b.pk, "LANDED", svc)
    RejectedRow.objects.create(batch=b, row_no=2, serial="H1", outcome="FAILED", raw={},
                               issues=[{"rule": "FIELD_VALIDATION_FAILED", "field": "nin", "reason": "nin fails format rule"}])
    RejectedRow.objects.create(batch=b, row_no=3, serial="H1", outcome="HELD", raw={},
                               issues=[{"rule": "HOUSEHOLD_HELD", "field": None, "reason": "Another row of this household failed: row 2"}])
    RejectedRow.objects.create(batch=b, row_no=4, serial="H2", outcome="FAILED", raw={},
                               issues=[{"rule": "FIELD_VALIDATION_FAILED", "field": "nin", "reason": "nin fails format rule"}])
    d = client_for(users[Role.READ_ONLY]).get(f"/api/v1/batches/{b.pk}/").json()
    assert [(t["label"], t["state"]) for t in d["timeline"]] == [
        ("Received", "done"), ("Landed", "done"), ("Checked", "running"), ("Awaiting approval", "waiting")]
    reasons = {r["rule"]: (r["rows"], r["households"]) for r in d["reject_reasons"]}
    assert reasons == {"FIELD_VALIDATION_FAILED": (2, 2), "HOUSEHOLD_HELD": (1, 1)}
    assert d["reject_reasons"][0]["label"] == "Value fails a field rule"


def test_stopped_batch_timeline(users, client_for, batch_factory):
    from apps.batches.status import Actor, transition

    b = batch_factory()
    transition(b.pk, "STOPPED", Actor(service="x"), reason="The file is empty.")
    d = client_for(users[Role.READ_ONLY]).get(f"/api/v1/batches/{b.pk}/").json()
    assert [t["state"] for t in d["timeline"]] == ["done", "stopped", "waiting", "waiting"]


# ---- rejects workbook ---------------------------------------------------------------------------------------------

def test_rejects_workbook_in_template_layout_with_reason_and_no_formulas(users, client_for, source, batch_factory):
    b = batch_factory(source=source, mapping=source.mappings.first(), file_name="people.xlsx")
    RejectedRow.objects.create(batch=b, row_no=7, serial="H1", outcome="FAILED",
                               raw={"nsr_household_serial": "H1", "given_name": "=HYPERLINK(\"x\")", "nin": "123"},
                               issues=[{"rule": "FIELD_VALIDATION_FAILED", "field": "nin", "reason": "nin fails format rule ^\\d{11}$"},
                                       {"rule": "FIELD_VALIDATION_FAILED", "field": "given_name", "reason": "given_name starts with a formula character"}])
    r = client_for(users[Role.OPERATOR]).get(f"/api/v1/batches/{b.pk}/rejects.xlsx")
    assert r.status_code == 200 and r["Content-Type"].startswith("application/vnd.openxmlformats")
    ws = load_workbook(io.BytesIO(b"".join(r.streaming_content))).active
    rows = list(ws.iter_rows(values_only=True))
    header = rows[0]
    columns = [f["source_column"] for f in source.mappings.first().config["fields"] if f.get("fill") == "source" and f.get("source_column")]
    assert list(header) == columns + ["Row in file", "Outcome", "Reason"]
    row = dict(zip(header, rows[1]))
    assert row["nsr_household_serial"] == "H1" and row["Row in file"] == 7 and row["Outcome"] == "FAILED"
    assert "nin: nin fails format rule" in row["Reason"] and "given_name:" in row["Reason"]
    assert ws.cell(row=2, column=header.index("given_name") + 1).data_type == "s"  # text, never a formula


def test_rejects_download_needs_upload_permission(users, client_for, batch_factory):
    b = batch_factory()
    assert client_for(users[Role.READ_ONLY]).get(f"/api/v1/batches/{b.pk}/rejects.xlsx").status_code == 403


# ---- sample files -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind,ok", [("valid", True), ("duplicates", True), ("schema-mismatch", True), ("template", True), ("malicious", False)])
def test_samples_are_built_from_the_mapping(users, client_for, source, kind, ok):
    r = client_for(users[Role.OPERATOR]).get(f"/api/v1/sources/nassco-nsr/samples/{kind}.xlsx")
    assert r.status_code == 200
    data = r.content
    assert check_upload("x.xlsx", len(data), "", data[:8], ["xlsx"], 10 << 20).ok is ok
    if ok:
        rows = list(load_workbook(io.BytesIO(data), read_only=True).active.iter_rows(values_only=True))
        cfg = source.mappings.first().config
        header = list(rows[0])
        if kind == "schema-mismatch":
            assert "nin" not in header and "first_name" in header
        else:
            assert header == [f["source_column"] for f in cfg["fields"] if f.get("fill") == "source" and f.get("source_column")]
        expected = {"template": 0, "valid": 20, "duplicates": 21, "schema-mismatch": 20}[kind]
        assert len(rows) - 1 == expected


def test_unknown_sample_and_read_only(users, client_for, source):
    assert client_for(users[Role.OPERATOR]).get("/api/v1/sources/nassco-nsr/samples/other.xlsx").status_code == 404
    assert client_for(users[Role.READ_ONLY]).get("/api/v1/sources/nassco-nsr/samples/valid.xlsx").status_code == 403
