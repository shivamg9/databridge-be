"""Rules the database enforces on its own: append-only audit, write-once landing, the jobs role's reach,
and the seed being safe to run twice."""

import os

import pytest
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction

from apps.audit.models import AppendOnlyError, AuditEntry
from apps.audit.service import audit


def test_audit_log_refuses_changes_through_the_orm(db):
    entry = audit("TEST", actor_label="tester")
    with pytest.raises(AppendOnlyError):
        entry.save()
    with pytest.raises(AppendOnlyError):
        entry.delete()
    with pytest.raises(AppendOnlyError):
        AuditEntry.objects.filter(pk=entry.pk).update(action="CHANGED")
    with pytest.raises(AppendOnlyError):
        AuditEntry.objects.all().delete()


@pytest.mark.parametrize("statement", [
    "UPDATE control.audit_log SET action = 'CHANGED'",
    "DELETE FROM control.audit_log",
    "TRUNCATE control.audit_log",
])
def test_audit_log_refuses_changes_in_sql(statement, db):
    audit("TEST", actor_label="tester")
    with connection.cursor() as cur:
        cur.execute("SET CONSTRAINTS ALL IMMEDIATE")  # run the test row's deferred FK checks first
    with pytest.raises(DatabaseError, match="append-only"), transaction.atomic(), connection.cursor() as cur:
        cur.execute(statement)


def test_audit_never_stores_secrets(db):
    entry = audit("TEST", actor_label="tester", detail={"password": "p", "token": "t", "note": "kept"})
    assert entry.detail == {"password": "[redacted]", "token": "[redacted]", "note": "kept"}


def test_landing_rows_are_write_once(batch_factory):
    batch = batch_factory()
    with connection.cursor() as cur:
        cur.execute("INSERT INTO landing.raw_row (batch_id, row_no, raw, file_checksum, received_at) "
                    "VALUES (%s, 1, '{}'::jsonb, '', now())", [batch.pk])
        # A repeated chunk is a no-op, never a duplicate.
        cur.execute("INSERT INTO landing.raw_row (batch_id, row_no, raw, file_checksum, received_at) "
                    "VALUES (%s, 1, '{}'::jsonb, '', now()) ON CONFLICT (batch_id, row_no) DO NOTHING", [batch.pk])
        cur.execute("SELECT count(*) FROM landing.raw_row WHERE batch_id = %s", [batch.pk])
        assert cur.fetchone()[0] == 1
    with pytest.raises(DatabaseError, match="write-once"), transaction.atomic(), connection.cursor() as cur:
        cur.execute("UPDATE landing.raw_row SET raw = '{\"x\": 1}'::jsonb WHERE batch_id = %s", [batch.pk])


def test_jobs_role_reaches_record_schemas_but_not_control(batch_factory, monkeypatch):
    monkeypatch.setenv("JOBS_DB_ROLE", "jobs_rw_test")
    monkeypatch.setenv("JOBS_DB_PASSWORD", os.environ.get("JOBS_DB_PASSWORD") or "test-only-password")
    batch = batch_factory()
    call_command("grant_jobs_role")
    call_command("grant_jobs_role")  # safe to run twice
    with connection.cursor() as cur:
        cur.execute("SET ROLE jobs_rw_test")
        try:
            cur.execute("INSERT INTO landing.raw_row (batch_id, row_no, raw, file_checksum, received_at) "
                        "VALUES (%s, 7, '{}'::jsonb, '', now())", [batch.pk])
            cur.execute("SELECT count(*) FROM staging.household")
            cur.execute("SELECT count(*) FROM rejects.row")
            cur.execute("SELECT count(*) FROM loaded.record")
            for table in ("control.batch", "control.audit_log", "control.app_user"):
                cur.execute("SAVEPOINT probe")
                with pytest.raises(DatabaseError, match="permission denied"):
                    cur.execute(f"SELECT 1 FROM {table} LIMIT 1")
                cur.execute("ROLLBACK TO SAVEPOINT probe")
        finally:
            cur.execute("RESET ROLE")


def test_seed_is_safe_to_run_twice(db, monkeypatch):
    from apps.accounts.models import User
    from apps.batches.models import Batch
    from apps.settings.models import AppSetting
    from apps.sources.models import Destination, Mapping, Source

    monkeypatch.setenv("SEED_ADMIN_PASSWORD", "admin-test-password")
    monkeypatch.setenv("SEED_OPERATOR_PASSWORD", "operator-test-password")
    monkeypatch.setenv("SEED_READONLY_PASSWORD", "readonly-test-password")
    monkeypatch.setenv("NSIPA_REGISTRY_ENDPOINT", "https://registry.example.test/api")
    monkeypatch.setenv("HELLO_BACKEND_BATCH_ID", "00000000-0000-4000-8000-000000000001")
    counts = []
    for _ in range(2):
        call_command("seed", stdout=open(os.devnull, "w"))
        counts.append((User.objects.count(), Source.objects.count(), Mapping.objects.count(),
                       Destination.objects.count(), AppSetting.objects.count(), Batch.objects.count()))
    assert counts[0] == counts[1] == (3, 1, 1, 1, 10, 1)

    source = Source.objects.get()
    assert source.name == "NASSCO National Social Registry"
    mapping = source.current_mapping
    cfg = mapping.config
    assert len(cfg["fields"]) == 145
    gender = next(f for f in cfg["fields"] if f["name"] == "gender")
    assert gender["code_list"] == "sex"
    assert {"code", "label"} <= set(cfg["code_lists"]["sex"][0])
    nin = next(f for f in cfg["fields"] if f["name"] == "nin")
    assert nin["regex"] == r"^\d{11}$" and nin["required"] == "conditional"
    assert next(f for f in cfg["fields"] if f["name"] == "member_count")["range"] == [1, 50]
    assert cfg["duplicate_key"]["primary"] == ["nin"]
    dest = Destination.objects.get()
    assert dest.name == "NSIPA Registry" and dest.endpoint == "https://registry.example.test/api" and dest.enabled
    assert "token" not in str(dest.config.get("auth", {})).replace("token_env", "")
    assert {u.role for u in User.objects.all()} == {"READ_ONLY", "OPERATOR", "PLATFORM_ADMIN"}
