"""The audit log is append-only, enforced in the database: UPDATE, DELETE and TRUNCATE are refused."""

from django.db import migrations

SQL = """
CREATE OR REPLACE FUNCTION control.audit_log_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'control.audit_log is append-only';
END $$;

DROP TRIGGER IF EXISTS audit_log_no_change ON control.audit_log;
CREATE TRIGGER audit_log_no_change BEFORE UPDATE OR DELETE ON control.audit_log
  FOR EACH ROW EXECUTE FUNCTION control.audit_log_append_only();

DROP TRIGGER IF EXISTS audit_log_no_truncate ON control.audit_log;
CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON control.audit_log
  FOR EACH STATEMENT EXECUTE FUNCTION control.audit_log_append_only();
"""

REVERSE = """
DROP TRIGGER IF EXISTS audit_log_no_truncate ON control.audit_log;
DROP TRIGGER IF EXISTS audit_log_no_change ON control.audit_log;
DROP FUNCTION IF EXISTS control.audit_log_append_only();
"""


class Migration(migrations.Migration):
    dependencies = [("audit", "0001_initial")]
    operations = [migrations.RunSQL(SQL, REVERSE)]
