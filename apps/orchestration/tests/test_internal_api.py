"""The internal API: service-token authentication, and the calls databridge-jobs makes."""

import pytest
from django.conf import settings

from apps.accounts.roles import Role
from apps.audit.models import AuditEntry
from apps.batches.models import BatchCheckpoint
from apps.batches.status import Status
from apps.sources.models import Destination, Mapping, Source

INTERNAL_URLS = [
    "/internal/v1/destinations/",
    "/internal/v1/settings/",
]


@pytest.fixture
def config(db):
    source = Source.objects.create(code="nassco-nsr", name="NASSCO National Social Registry")
    Mapping.objects.create(source=source, version=1, status=Mapping.Status.PUBLISHED,
                           config={"fields": [{"name": "nin"}], "duplicate_key": {"primary": ["nin"]}})
    Destination.objects.create(code="nsipa-registry", name="NSIPA Registry", connector_type="nsipa_registry")
    Destination.objects.create(code="off", name="Disabled", connector_type="x", enabled=False)
    return source


# --- authentication ----------------------------------------------------------------------------------

@pytest.mark.parametrize("url", INTERNAL_URLS)
def test_no_token_is_refused(url, client_for, db):
    assert client_for().get(url).status_code == 401


@pytest.mark.parametrize("url", INTERNAL_URLS)
@pytest.mark.parametrize("header", ["Bearer wrong-token", "Token " + "y" * 10, "Bearer", "Basic abc"])
def test_wrong_token_is_refused(url, header, client_for, db):
    client = client_for()
    client.credentials(HTTP_AUTHORIZATION=header)
    assert client.get(url).status_code == 401


@pytest.mark.parametrize("role", [Role.READ_ONLY, Role.OPERATOR, Role.PLATFORM_ADMIN])
def test_user_jwt_is_refused_on_internal_api(role, users, client_for):
    assert client_for(users[role]).get("/internal/v1/destinations/").status_code == 401


def test_service_token_is_refused_on_public_api(service_client, db):
    assert service_client.get("/api/v1/batches/").status_code == 401
    assert service_client.get("/api/v1/auth/me/").status_code == 401


def test_token_is_not_echoed_in_errors(client_for, db):
    client = client_for()
    client.credentials(HTTP_AUTHORIZATION="Bearer wrong-token-value")
    body = client.get("/internal/v1/destinations/").content.decode()
    assert "wrong-token-value" not in body and settings.INTERNAL_SERVICE_TOKEN not in body


# --- reads ----------------------------------------------------------------------------------------------

def test_destinations_lists_enabled_only(service_client, config):
    response = service_client.get("/internal/v1/destinations/")
    assert response.status_code == 200
    assert [d["name"] for d in response.json()] == ["NSIPA Registry"]


def test_published_mapping_by_source_code(service_client, config):
    response = service_client.get("/internal/v1/sources/nassco-nsr/mapping/")
    assert response.status_code == 200
    assert response.json()["config"]["duplicate_key"] == {"primary": ["nin"]}
    assert service_client.get("/internal/v1/sources/unknown/mapping/").status_code == 404


def test_settings_values_include_defaults(service_client, db):
    values = service_client.get("/internal/v1/settings/").json()
    assert values["hold_threshold_pct"] == 20 and values["chunk_rows"] == 1000


# --- status changes -----------------------------------------------------------------------------------

def status_url(batch):
    return f"/internal/v1/batches/{batch.pk}/status/"


def test_allowed_status_change(service_client, batch_factory):
    batch = batch_factory(Status.RECEIVED)
    response = service_client.post(status_url(batch), {"to": "LANDED", "stage_counts": {"landing": {"rows": 5}}}, format="json")
    assert response.status_code == 200
    body = response.json()
    assert body["changed"] is True and body["from_status"] == "RECEIVED" and body["batch"]["status"] == "LANDED"
    entry = AuditEntry.objects.get(action="BATCH_LANDED", target_id=str(batch.pk))
    assert entry.actor_label == settings.INTERNAL_SERVICE_NAME and entry.role == "SERVICE" and entry.origin == "jobs"


def test_refused_status_change_is_409(service_client, batch_factory):
    batch = batch_factory(Status.RECEIVED)
    response = service_client.post(status_url(batch), {"to": "LOADING"}, format="json")
    assert response.status_code == 409
    assert response.json()["code"] == "status_not_allowed"


def test_repeated_status_change_is_a_noop(service_client, batch_factory):
    batch = batch_factory(Status.RECEIVED)
    service_client.post(status_url(batch), {"to": "LANDED"}, format="json")
    again = service_client.post(status_url(batch), {"to": "LANDED"}, format="json")
    assert again.status_code == 200 and again.json()["changed"] is False


def test_service_cannot_approve(service_client, batch_factory, users):
    batch = batch_factory(Status.PENDING_APPROVAL, submitted_by=users[Role.OPERATOR])
    response = service_client.post(status_url(batch), {"to": "APPROVED"}, format="json")
    assert response.status_code == 403


def test_unknown_batch_is_404(service_client, db):
    response = service_client.post("/internal/v1/batches/00000000-0000-4000-8000-0000000000ff/status/", {"to": "LANDED"}, format="json")
    assert response.status_code == 404


# --- checkpoints, stage reports, job runs ---------------------------------------------------------------------

def test_checkpoint_starts_at_minus_one_and_is_upserted(service_client, batch_factory):
    batch = batch_factory()
    url = f"/internal/v1/batches/{batch.pk}/checkpoints/land/"
    assert service_client.get(url).json()["last_chunk_done"] == -1
    for _ in range(2):  # safe to repeat
        assert service_client.put(url, {"last_chunk_done": 3}, format="json").status_code == 200
    assert service_client.put(url, {"last_chunk_done": 4}, format="json").json()["last_chunk_done"] == 4
    assert BatchCheckpoint.objects.filter(batch=batch, step="land").count() == 1


def test_stage_report_merges_counts(service_client, batch_factory):
    batch = batch_factory(stage_counts={"landing": {"rows": 1}})
    response = service_client.post(f"/internal/v1/batches/{batch.pk}/stage-report/",
                                   {"stage": "transform", "counts": {"chunks_done": 2}}, format="json")
    assert response.status_code == 204
    batch.refresh_from_db()
    assert batch.stage_counts == {"landing": {"rows": 1}, "transform": {"chunks_done": 2}}


def test_job_run_state_update(service_client, batch_factory):
    from apps.orchestration.models import JobRun

    batch = batch_factory()
    JobRun.objects.create(batch=batch, dag_id="cct_ingest", run_id=f"cct_ingest__{batch.pk}")
    url = f"/internal/v1/job-runs/cct_ingest__{batch.pk}/"
    response = service_client.patch(url, {"state": "RUNNING"}, format="json")
    assert response.status_code == 200 and response.json()["state"] == "RUNNING"
    assert service_client.patch(url, {"state": "NOPE"}, format="json").status_code == 400
